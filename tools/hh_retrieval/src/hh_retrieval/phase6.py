from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from urllib.parse import parse_qsl, urlparse

from .contracts import FailureKind, PageCompletion, PartitionCompletion, SearchRequest
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    Phase3InputError,
    TransportAFetchOutcome,
    _validate_delay,
    build_page_url,
)
from .phase5 import (
    PageFetcher,
    RetrievalQueryRunner,
    SQLiteRetrievalStore,
    StoreIntegrityError,
    _validate_card_for_request,
    _validate_fetch_outcome,
    compute_query_fingerprint,
)
from .phase6_migrations import Phase6MigrationError, ensure_phase6_schema

_SUPPORTED_SORTING = "publication_time_desc"
_SUPPORTED_ORDER_BY = "publication_time"
CONVERGENCE_POLICY_VERSION = "phase6-strict-full-reread-v1"


class Phase6InputError(ValueError):
    """Raised when the initial convergence policy cannot establish a stable contract."""


class ConvergenceReason(str, Enum):
    STABLE_FULL_REREAD = "STABLE_FULL_REREAD"
    TRAVERSAL_FAILED = "TRAVERSAL_FAILED"
    NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE = "NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE"
    NONEMPTY_AFTER_EMPTY_BOUNDARY = "NONEMPTY_AFTER_EMPTY_BOUNDARY"
    DUPLICATE_ID_WITHIN_PAGE = "DUPLICATE_ID_WITHIN_PAGE"
    DUPLICATE_ID_ACROSS_PAGES = "DUPLICATE_ID_ACROSS_PAGES"
    ORDERING_EVIDENCE_MISSING = "ORDERING_EVIDENCE_MISSING"
    ORDERING_INCONSISTENT = "ORDERING_INCONSISTENT"
    VERIFICATION_FETCH_FAILED = "VERIFICATION_FETCH_FAILED"
    STALE_EMPTY_BOUNDARY = "STALE_EMPTY_BOUNDARY"
    REORDERED_PAGE = "REORDERED_PAGE"
    PAGE_BOUNDARY_DRIFT = "PAGE_BOUNDARY_DRIFT"
    ORDER_KEY_DRIFT = "ORDER_KEY_DRIFT"
    SNAPSHOT_SET_DRIFT = "SNAPSHOT_SET_DRIFT"
    PRIOR_CONVERGENCE_FAILURE_REQUIRES_NEW_RUN = (
        "PRIOR_CONVERGENCE_FAILURE_REQUIRES_NEW_RUN"
    )


@dataclass(frozen=True, slots=True)
class PageConvergenceEvidence:
    page_index: int
    card_count: int
    attempts: int
    id_sequence_digest: str
    id_set_digest: str
    first_published_at: datetime | None
    last_published_at: datetime | None

    def as_dict(self) -> dict[str, object]:
        return {
            "page_index": self.page_index,
            "card_count": self.card_count,
            "attempts": self.attempts,
            "id_sequence_digest": self.id_sequence_digest,
            "id_set_digest": self.id_set_digest,
            "first_published_at": _optional_datetime_text(self.first_published_at),
            "last_published_at": _optional_datetime_text(self.last_published_at),
        }


@dataclass(frozen=True, slots=True)
class PartitionConvergenceResult:
    completion: PartitionCompletion
    failure: FailureKind | None
    reason: ConvergenceReason
    run_id: str
    query_id: str
    partition_id: str
    query_fingerprint: str
    convergence_policy_version: str
    convergence_fingerprint: str
    max_page: int
    terminal_empty_page: int | None
    traversal_pages_fetched: tuple[int, ...]
    verification_pages: tuple[int, ...]
    raw_card_count: int
    unique_id_count: int
    duplicate_id_count: int
    invocation_traversal_digest: str | None
    verification_digest: str | None
    prior_failure_reason: str | None
    page_evidence: tuple[PageConvergenceEvidence, ...]

    @property
    def complete(self) -> bool:
        return self.completion is PartitionCompletion.COMPLETE

    def as_dict(self) -> dict[str, object]:
        return {
            "completion": self.completion.value,
            "failure": self.failure.value if self.failure else None,
            "reason": self.reason.value,
            "run_id": self.run_id,
            "query_id": self.query_id,
            "partition_id": self.partition_id,
            "query_fingerprint": self.query_fingerprint,
            "convergence_policy_version": self.convergence_policy_version,
            "convergence_fingerprint": self.convergence_fingerprint,
            "max_page": self.max_page,
            "terminal_empty_page": self.terminal_empty_page,
            "traversal_pages_fetched": list(self.traversal_pages_fetched),
            "verification_pages": list(self.verification_pages),
            "raw_card_count": self.raw_card_count,
            "unique_id_count": self.unique_id_count,
            "duplicate_id_count": self.duplicate_id_count,
            "invocation_traversal_digest": self.invocation_traversal_digest,
            "verification_digest": self.verification_digest,
            "prior_failure_reason": self.prior_failure_reason,
            "page_evidence": [page.as_dict() for page in self.page_evidence],
        }


@dataclass(frozen=True, slots=True)
class _PageSnapshot:
    page_index: int
    ids: tuple[str, ...]
    publication_keys: tuple[datetime | None, ...]
    attempts: int


@dataclass(frozen=True, slots=True)
class _SweepAnalysis:
    terminal_empty_page: int | None
    raw_card_count: int
    unique_ids: frozenset[str]
    duplicate_id_count: int
    digest: str
    page_evidence: tuple[PageConvergenceEvidence, ...]
    failure_reason: ConvergenceReason | None


@dataclass(frozen=True, slots=True)
class _PoisonedSnapshot:
    query_fingerprint: str
    convergence_fingerprint: str
    reason: str
    terminal_empty_page: int | None
    raw_card_count: int
    unique_id_count: int
    duplicate_id_count: int
    verification_digest: str | None


class _RecordingFetcher:
    def __init__(self, delegate: PageFetcher) -> None:
        self._delegate = delegate
        self.outcomes: list[TransportAFetchOutcome] = []

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        outcome = self._delegate.fetch(request)
        self.outcomes.append(outcome)
        return outcome


class PartitionConvergenceRunner:
    """Strict synthetic-first convergence wrapper around the Phase 5 runner.

    Initial policy deliberately uses exact comparisons, not a guessed tolerance:
    checkpointed traversal -> full reread A -> full reread B -> exact drift checks.
    A proven convergence failure poisons that snapshot identity and requires a new run.
    """

    def __init__(
        self,
        *,
        fetcher: PageFetcher,
        store: SQLiteRetrievalStore,
        clock: Callable[[], datetime] | None = None,
        inter_page_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._fetcher = fetcher
        self._store = store
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        try:
            self._delay = _validate_delay(inter_page_delay_seconds)
        except Phase3InputError as exc:
            raise Phase6InputError("Phase 6 requires bounded Transport A pacing.") from exc
        self._sleeper = sleeper
        try:
            with self._store._connect() as connection:
                ensure_phase6_schema(connection)
        except Phase6MigrationError as exc:
            raise StoreIntegrityError("Phase 6 additive schema is incompatible.") from exc

    def run(
        self,
        *,
        run_id: str,
        scope_revision: str,
        query_id: str,
        partition_id: str,
        base_url: str,
        sorting: str,
        max_page: int,
    ) -> PartitionConvergenceResult:
        _validate_stable_sort(base_url=base_url, sorting=sorting)
        query_fingerprint = compute_query_fingerprint(
            scope_revision=scope_revision,
            query_id=query_id,
            partition_id=partition_id,
            base_url=base_url,
            sorting=sorting,
            max_page=max_page,
        )
        convergence_fingerprint = _compute_convergence_fingerprint(query_fingerprint)

        poisoned = self._load_poison(
            run_id=run_id,
            query_id=query_id,
            partition_id=partition_id,
        )
        if poisoned is not None:
            if (
                poisoned.query_fingerprint != query_fingerprint
                or poisoned.convergence_fingerprint != convergence_fingerprint
            ):
                raise StoreIntegrityError(
                    "Poisoned convergence snapshot fingerprint disagrees with the requested run."
                )
            return PartitionConvergenceResult(
                completion=PartitionCompletion.INCOMPLETE,
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=ConvergenceReason.PRIOR_CONVERGENCE_FAILURE_REQUIRES_NEW_RUN,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_policy_version=CONVERGENCE_POLICY_VERSION,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                terminal_empty_page=poisoned.terminal_empty_page,
                traversal_pages_fetched=(),
                verification_pages=(),
                raw_card_count=poisoned.raw_card_count,
                unique_id_count=poisoned.unique_id_count,
                duplicate_id_count=poisoned.duplicate_id_count,
                invocation_traversal_digest=None,
                verification_digest=poisoned.verification_digest,
                prior_failure_reason=poisoned.reason,
                page_evidence=(),
            )

        result = self._run_unfinalized(
            run_id=run_id,
            scope_revision=scope_revision,
            query_id=query_id,
            partition_id=partition_id,
            base_url=base_url,
            sorting=sorting,
            max_page=max_page,
            query_fingerprint=query_fingerprint,
            convergence_fingerprint=convergence_fingerprint,
        )
        if result.failure is FailureKind.CONVERGENCE_FAILED:
            self._record_poison(result)
        return result

    def _run_unfinalized(
        self,
        *,
        run_id: str,
        scope_revision: str,
        query_id: str,
        partition_id: str,
        base_url: str,
        sorting: str,
        max_page: int,
        query_fingerprint: str,
        convergence_fingerprint: str,
    ) -> PartitionConvergenceResult:
        recording = _RecordingFetcher(self._fetcher)
        phase5_runner = RetrievalQueryRunner(
            fetcher=recording,
            store=self._store,
            clock=self._clock,
            inter_page_delay_seconds=self._delay,
            sleeper=self._sleeper,
        )
        traversal = phase5_runner.run(
            run_id=run_id,
            scope_revision=scope_revision,
            query_id=query_id,
            partition_id=partition_id,
            base_url=base_url,
            sorting=sorting,
            max_page=max_page,
        )
        if traversal.query_fingerprint != query_fingerprint:
            raise StoreIntegrityError("Phase 5 and Phase 6 query fingerprints disagree.")

        traversal_snapshots = _successful_snapshots(recording.outcomes)
        invocation_digest = _digest_sweep(traversal_snapshots) if traversal_snapshots else None
        if traversal.failure is not None:
            return self._incomplete(
                failure=traversal.failure,
                reason=ConvergenceReason.TRAVERSAL_FAILED,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=(),
                analysis=_analyze_sweep(traversal_snapshots),
                invocation_traversal_digest=invocation_digest,
                verification_digest=None,
            )

        first_sweep, first_failure = self._fetch_full_sweep(
            query_id=query_id,
            partition_id=partition_id,
            base_url=base_url,
            max_page=max_page,
            delay_before_first=bool(recording.outcomes),
        )
        if first_failure is not None:
            return self._incomplete(
                failure=first_failure,
                reason=ConvergenceReason.VERIFICATION_FETCH_FAILED,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in first_sweep),
                analysis=_analyze_sweep(first_sweep),
                invocation_traversal_digest=invocation_digest,
                verification_digest=None,
            )

        first_analysis = _analyze_sweep(first_sweep)
        if first_analysis.failure_reason is not None:
            return self._incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=first_analysis.failure_reason,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in first_sweep),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=first_analysis.digest,
            )

        traversal_compare_reason = _compare_recorded_subset(traversal_snapshots, first_sweep)
        if traversal_compare_reason is not None:
            return self._incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=traversal_compare_reason,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in first_sweep),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=first_analysis.digest,
            )

        stored_ids = frozenset(
            self._store.seen_ids(run_id=run_id, query_id=query_id, partition_id=partition_id)
        )
        if stored_ids != first_analysis.unique_ids:
            return self._incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=ConvergenceReason.SNAPSHOT_SET_DRIFT,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in first_sweep),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=first_analysis.digest,
            )

        second_sweep, second_failure = self._fetch_full_sweep(
            query_id=query_id,
            partition_id=partition_id,
            base_url=base_url,
            max_page=max_page,
            delay_before_first=True,
        )
        if second_failure is not None:
            return self._incomplete(
                failure=second_failure,
                reason=ConvergenceReason.VERIFICATION_FETCH_FAILED,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(
                    page.page_index for page in (*first_sweep, *second_sweep)
                ),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=first_analysis.digest,
            )

        compare_reason = _compare_full_sweeps(first_sweep, second_sweep)
        if compare_reason is not None:
            return self._incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=compare_reason,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(
                    page.page_index for page in (*first_sweep, *second_sweep)
                ),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=_digest_sweep(second_sweep),
            )

        second_analysis = _analyze_sweep(second_sweep)
        if second_analysis.failure_reason is not None:
            return self._incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=second_analysis.failure_reason,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(
                    page.page_index for page in (*first_sweep, *second_sweep)
                ),
                analysis=second_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=second_analysis.digest,
            )

        if first_analysis.unique_ids != second_analysis.unique_ids:
            return self._incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=ConvergenceReason.SNAPSHOT_SET_DRIFT,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(
                    page.page_index for page in (*first_sweep, *second_sweep)
                ),
                analysis=second_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=second_analysis.digest,
            )

        return PartitionConvergenceResult(
            completion=PartitionCompletion.COMPLETE,
            failure=None,
            reason=ConvergenceReason.STABLE_FULL_REREAD,
            run_id=run_id,
            query_id=query_id,
            partition_id=partition_id,
            query_fingerprint=query_fingerprint,
            convergence_policy_version=CONVERGENCE_POLICY_VERSION,
            convergence_fingerprint=convergence_fingerprint,
            max_page=max_page,
            terminal_empty_page=second_analysis.terminal_empty_page,
            traversal_pages_fetched=traversal.pages_fetched,
            verification_pages=tuple(page.page_index for page in (*first_sweep, *second_sweep)),
            raw_card_count=second_analysis.raw_card_count,
            unique_id_count=len(second_analysis.unique_ids),
            duplicate_id_count=second_analysis.duplicate_id_count,
            invocation_traversal_digest=invocation_digest,
            verification_digest=second_analysis.digest,
            prior_failure_reason=None,
            page_evidence=second_analysis.page_evidence,
        )

    def _fetch_full_sweep(
        self,
        *,
        query_id: str,
        partition_id: str,
        base_url: str,
        max_page: int,
        delay_before_first: bool,
    ) -> tuple[tuple[_PageSnapshot, ...], FailureKind | None]:
        snapshots: list[_PageSnapshot] = []
        for page_index in range(max_page + 1):
            if delay_before_first or page_index > 0:
                self._sleeper(self._delay)
            request = SearchRequest(
                query_id=query_id,
                partition_id=partition_id,
                url=build_page_url(base_url, page_index),
                page_index=page_index,
            )
            outcome = self._fetcher.fetch(request)
            _validate_fetch_outcome(outcome, expected=request)
            if outcome.page.completion is not PageCompletion.OK:
                return tuple(snapshots), outcome.page.failure
            for card in outcome.page.cards:
                _validate_card_for_request(card, request=request)
            snapshots.append(_snapshot(outcome))
        return tuple(snapshots), None

    def _incomplete(
        self,
        *,
        failure: FailureKind | None,
        reason: ConvergenceReason,
        run_id: str,
        query_id: str,
        partition_id: str,
        query_fingerprint: str,
        convergence_fingerprint: str,
        max_page: int,
        traversal_pages_fetched: tuple[int, ...],
        verification_pages: tuple[int, ...],
        analysis: _SweepAnalysis,
        invocation_traversal_digest: str | None,
        verification_digest: str | None,
    ) -> PartitionConvergenceResult:
        return PartitionConvergenceResult(
            completion=PartitionCompletion.INCOMPLETE,
            failure=failure,
            reason=reason,
            run_id=run_id,
            query_id=query_id,
            partition_id=partition_id,
            query_fingerprint=query_fingerprint,
            convergence_policy_version=CONVERGENCE_POLICY_VERSION,
            convergence_fingerprint=convergence_fingerprint,
            max_page=max_page,
            terminal_empty_page=analysis.terminal_empty_page,
            traversal_pages_fetched=traversal_pages_fetched,
            verification_pages=verification_pages,
            raw_card_count=analysis.raw_card_count,
            unique_id_count=len(analysis.unique_ids),
            duplicate_id_count=analysis.duplicate_id_count,
            invocation_traversal_digest=invocation_traversal_digest,
            verification_digest=verification_digest,
            prior_failure_reason=None,
            page_evidence=analysis.page_evidence,
        )

    def _load_poison(
        self,
        *,
        run_id: str,
        query_id: str,
        partition_id: str,
    ) -> _PoisonedSnapshot | None:
        with self._store._connect() as connection:
            row = connection.execute(
                """
                SELECT query_fingerprint, convergence_fingerprint, reason,
                       terminal_empty_page, raw_card_count, unique_id_count,
                       duplicate_id_count, verification_digest
                FROM phase6_poisoned_snapshots
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, query_id, partition_id),
            ).fetchone()
        if row is None:
            return None
        return _PoisonedSnapshot(
            query_fingerprint=row["query_fingerprint"],
            convergence_fingerprint=row["convergence_fingerprint"],
            reason=row["reason"],
            terminal_empty_page=row["terminal_empty_page"],
            raw_card_count=int(row["raw_card_count"]),
            unique_id_count=int(row["unique_id_count"]),
            duplicate_id_count=int(row["duplicate_id_count"]),
            verification_digest=row["verification_digest"],
        )

    def _record_poison(self, result: PartitionConvergenceResult) -> None:
        if result.failure is not FailureKind.CONVERGENCE_FAILED:
            return
        detected_at = _datetime_text(self._clock())
        with self._store._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO phase6_poisoned_snapshots(
                    run_id, query_id, partition_id, query_fingerprint,
                    convergence_fingerprint, reason, terminal_empty_page,
                    raw_card_count, unique_id_count, duplicate_id_count,
                    verification_digest, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.run_id,
                    result.query_id,
                    result.partition_id,
                    result.query_fingerprint,
                    result.convergence_fingerprint,
                    result.reason.value,
                    result.terminal_empty_page,
                    result.raw_card_count,
                    result.unique_id_count,
                    result.duplicate_id_count,
                    result.verification_digest,
                    detected_at,
                ),
            )
        stored = self._load_poison(
            run_id=result.run_id,
            query_id=result.query_id,
            partition_id=result.partition_id,
        )
        if stored is None or (
            stored.query_fingerprint != result.query_fingerprint
            or stored.convergence_fingerprint != result.convergence_fingerprint
            or stored.reason != result.reason.value
        ):
            raise StoreIntegrityError("Phase 6 convergence-failure ledger disagrees with result.")


def _validate_stable_sort(*, base_url: str, sorting: str) -> None:
    if sorting != _SUPPORTED_SORTING:
        raise Phase6InputError(
            "Phase 6 initial policy supports only publication_time_desc stable ordering."
        )
    parsed = urlparse(base_url)
    order_values = [
        value
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key == "order_by"
    ]
    if order_values != [_SUPPORTED_ORDER_BY]:
        raise Phase6InputError(
            "Phase 6 requires exactly one order_by=publication_time query parameter."
        )


def _successful_snapshots(outcomes: list[TransportAFetchOutcome]) -> tuple[_PageSnapshot, ...]:
    snapshots: list[_PageSnapshot] = []
    for outcome in outcomes:
        if outcome.page.completion is not PageCompletion.OK:
            break
        snapshots.append(_snapshot(outcome))
    return tuple(snapshots)


def _snapshot(outcome: TransportAFetchOutcome) -> _PageSnapshot:
    return _PageSnapshot(
        page_index=outcome.page.request.page_index,
        ids=tuple(card.vacancy_id for card in outcome.page.cards),
        publication_keys=tuple(card.published_at for card in outcome.page.cards),
        attempts=outcome.attempts,
    )


def _analyze_sweep(pages: tuple[_PageSnapshot, ...]) -> _SweepAnalysis:
    raw_count = 0
    all_ids: list[str] = []
    terminal_empty_page: int | None = None
    page_evidence: list[PageConvergenceEvidence] = []

    for expected_index, page in enumerate(pages):
        if page.page_index != expected_index:
            return _analysis_failure(
                pages,
                ConvergenceReason.PAGE_BOUNDARY_DRIFT,
                terminal_empty_page=terminal_empty_page,
            )
        raw_count += len(page.ids)
        if len(set(page.ids)) != len(page.ids):
            return _analysis_failure(
                pages,
                ConvergenceReason.DUPLICATE_ID_WITHIN_PAGE,
                terminal_empty_page=terminal_empty_page,
            )
        if not page.ids:
            if terminal_empty_page is None:
                terminal_empty_page = page.page_index
        elif terminal_empty_page is not None:
            return _analysis_failure(
                pages,
                ConvergenceReason.NONEMPTY_AFTER_EMPTY_BOUNDARY,
                terminal_empty_page=terminal_empty_page,
            )

        page_evidence.append(_page_evidence(page))
        all_ids.extend(page.ids)

    if terminal_empty_page is None:
        return _analysis_failure(
            pages,
            ConvergenceReason.NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE,
            terminal_empty_page=None,
        )

    duplicate_count = len(all_ids) - len(set(all_ids))
    if duplicate_count:
        return _analysis_failure(
            pages,
            ConvergenceReason.DUPLICATE_ID_ACROSS_PAGES,
            terminal_empty_page=terminal_empty_page,
        )

    previous: datetime | None = None
    for page in pages:
        for publication_key in page.publication_keys:
            if publication_key is None or publication_key.tzinfo is None:
                return _analysis_failure(
                    pages,
                    ConvergenceReason.ORDERING_EVIDENCE_MISSING,
                    terminal_empty_page=terminal_empty_page,
                )
            if previous is not None and publication_key > previous:
                return _analysis_failure(
                    pages,
                    ConvergenceReason.ORDERING_INCONSISTENT,
                    terminal_empty_page=terminal_empty_page,
                )
            previous = publication_key

    return _SweepAnalysis(
        terminal_empty_page=terminal_empty_page,
        raw_card_count=raw_count,
        unique_ids=frozenset(all_ids),
        duplicate_id_count=0,
        digest=_digest_sweep(pages),
        page_evidence=tuple(page_evidence),
        failure_reason=None,
    )


def _analysis_failure(
    pages: tuple[_PageSnapshot, ...],
    reason: ConvergenceReason,
    *,
    terminal_empty_page: int | None,
) -> _SweepAnalysis:
    all_ids = [vacancy_id for page in pages for vacancy_id in page.ids]
    return _SweepAnalysis(
        terminal_empty_page=terminal_empty_page,
        raw_card_count=len(all_ids),
        unique_ids=frozenset(all_ids),
        duplicate_id_count=len(all_ids) - len(set(all_ids)),
        digest=_digest_sweep(pages),
        page_evidence=tuple(_page_evidence(page) for page in pages),
        failure_reason=reason,
    )


def _compare_recorded_subset(
    recorded: tuple[_PageSnapshot, ...],
    reread: tuple[_PageSnapshot, ...],
) -> ConvergenceReason | None:
    reread_by_page = {page.page_index: page for page in reread}
    for page in recorded:
        peer = reread_by_page.get(page.page_index)
        if peer is None:
            return ConvergenceReason.PAGE_BOUNDARY_DRIFT
        reason = _compare_page(page, peer)
        if reason is not None:
            return reason
    return None


def _compare_full_sweeps(
    first: tuple[_PageSnapshot, ...],
    second: tuple[_PageSnapshot, ...],
) -> ConvergenceReason | None:
    if len(first) != len(second):
        return ConvergenceReason.PAGE_BOUNDARY_DRIFT
    for left, right in zip(first, second, strict=True):
        if left.page_index != right.page_index:
            return ConvergenceReason.PAGE_BOUNDARY_DRIFT
        reason = _compare_page(left, right)
        if reason is not None:
            return reason
    return None


def _compare_page(left: _PageSnapshot, right: _PageSnapshot) -> ConvergenceReason | None:
    if left.ids != right.ids:
        if not left.ids and right.ids:
            return ConvergenceReason.STALE_EMPTY_BOUNDARY
        if set(left.ids) == set(right.ids):
            return ConvergenceReason.REORDERED_PAGE
        return ConvergenceReason.PAGE_BOUNDARY_DRIFT
    if left.publication_keys != right.publication_keys:
        return ConvergenceReason.ORDER_KEY_DRIFT
    return None


def _page_evidence(page: _PageSnapshot) -> PageConvergenceEvidence:
    return PageConvergenceEvidence(
        page_index=page.page_index,
        card_count=len(page.ids),
        attempts=page.attempts,
        id_sequence_digest=_digest_ids(page.ids, sort_ids=False),
        id_set_digest=_digest_ids(page.ids, sort_ids=True),
        first_published_at=page.publication_keys[0] if page.publication_keys else None,
        last_published_at=page.publication_keys[-1] if page.publication_keys else None,
    )


def _digest_ids(ids: tuple[str, ...], *, sort_ids: bool) -> str:
    values = sorted(ids) if sort_ids else list(ids)
    payload = "\n".join(values).encode("ascii", errors="strict")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _digest_sweep(pages: tuple[_PageSnapshot, ...]) -> str:
    payload = [
        {
            "page": page.page_index,
            "ids": list(page.ids),
            "published_at": [
                value.isoformat() if value is not None else None for value in page.publication_keys
            ],
        }
        for page in pages
    ]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _compute_convergence_fingerprint(query_fingerprint: str) -> str:
    payload = {
        "query_fingerprint": query_fingerprint,
        "policy_version": CONVERGENCE_POLICY_VERSION,
        "terminal_empty_required": True,
        "verification_sweeps": 2,
        "page_comparison": "exact_id_sequence_and_publication_key",
        "duplicate_id_tolerance": 0,
        "ordering": _SUPPORTED_SORTING,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _datetime_text(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise Phase6InputError("Phase 6 evidence timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _optional_datetime_text(value: datetime | None) -> str | None:
    return None if value is None else _datetime_text(value)
