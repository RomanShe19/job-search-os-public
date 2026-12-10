from __future__ import annotations

import hashlib
import json

from .contracts import FailureKind, PartitionCompletion
from .phase5 import RetrievalQueryRunner, StoreIntegrityError, compute_query_fingerprint
from .phase6 import (
    ConvergenceReason,
    PageConvergenceEvidence,
    PartitionConvergenceResult,
    PartitionConvergenceRunner,
    _RecordingFetcher,
    _SweepAnalysis,
    _analysis_failure,
    _compare_full_sweeps,
    _compare_recorded_subset,
    _digest_sweep,
    _page_evidence,
    _successful_snapshots,
    _validate_stable_sort,
)

CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2 = "phase6-site-stable-reread-v2"


class SiteStablePartitionConvergenceRunner(PartitionConvergenceRunner):
    """Phase 11 adapter for the live hh.ru website search surface.

    Frozen Phase 6 v1 remains unchanged. This policy keeps strict traversal/full-reread
    equality, terminal-empty, duplicate, page-boundary, ID-sequence and publication-key
    drift checks, but does not assume the website's visible result list is globally
    monotonic by publication time. Promotion slots can violate that independent invariant.
    """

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
        convergence_fingerprint = _compute_site_convergence_fingerprint(query_fingerprint)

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
                convergence_policy_version=CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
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

        result = self._run_site_unfinalized(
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

    def _run_site_unfinalized(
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
            raise StoreIntegrityError("Phase 5 and site-stable convergence fingerprints disagree.")

        traversal_snapshots = _successful_snapshots(recording.outcomes)
        invocation_digest = _digest_sweep(traversal_snapshots) if traversal_snapshots else None
        if traversal.failure is not None:
            return self._site_incomplete(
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
                analysis=_analyze_site_sweep(traversal_snapshots),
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
            return self._site_incomplete(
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
                analysis=_analyze_site_sweep(first_sweep),
                invocation_traversal_digest=invocation_digest,
                verification_digest=None,
            )

        first_analysis = _analyze_site_sweep(first_sweep)
        if first_analysis.failure_reason is not None:
            return self._site_incomplete(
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
            return self._site_incomplete(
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
            return self._site_incomplete(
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
            return self._site_incomplete(
                failure=second_failure,
                reason=ConvergenceReason.VERIFICATION_FETCH_FAILED,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in (*first_sweep, *second_sweep)),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=first_analysis.digest,
            )

        compare_reason = _compare_full_sweeps(first_sweep, second_sweep)
        if compare_reason is not None:
            return self._site_incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=compare_reason,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in (*first_sweep, *second_sweep)),
                analysis=first_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=_digest_sweep(second_sweep),
            )

        second_analysis = _analyze_site_sweep(second_sweep)
        if second_analysis.failure_reason is not None:
            return self._site_incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=second_analysis.failure_reason,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in (*first_sweep, *second_sweep)),
                analysis=second_analysis,
                invocation_traversal_digest=invocation_digest,
                verification_digest=second_analysis.digest,
            )

        if first_analysis.unique_ids != second_analysis.unique_ids:
            return self._site_incomplete(
                failure=FailureKind.CONVERGENCE_FAILED,
                reason=ConvergenceReason.SNAPSHOT_SET_DRIFT,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                query_fingerprint=query_fingerprint,
                convergence_fingerprint=convergence_fingerprint,
                max_page=max_page,
                traversal_pages_fetched=traversal.pages_fetched,
                verification_pages=tuple(page.page_index for page in (*first_sweep, *second_sweep)),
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
            convergence_policy_version=CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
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

    def _site_incomplete(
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
            convergence_policy_version=CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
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


def _analyze_site_sweep(pages) -> _SweepAnalysis:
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

    for page in pages:
        for publication_key in page.publication_keys:
            if publication_key is None or publication_key.tzinfo is None:
                return _analysis_failure(
                    pages,
                    ConvergenceReason.ORDERING_EVIDENCE_MISSING,
                    terminal_empty_page=terminal_empty_page,
                )

    return _SweepAnalysis(
        terminal_empty_page=terminal_empty_page,
        raw_card_count=raw_count,
        unique_ids=frozenset(all_ids),
        duplicate_id_count=0,
        digest=_digest_sweep(pages),
        page_evidence=tuple(page_evidence),
        failure_reason=None,
    )


def _compute_site_convergence_fingerprint(query_fingerprint: str) -> str:
    payload = {
        "query_fingerprint": query_fingerprint,
        "policy_version": CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
        "terminal_empty_required": True,
        "verification_sweeps": 2,
        "page_comparison": "exact_id_sequence_and_publication_key",
        "duplicate_id_tolerance": 0,
        "publication_key_required": True,
        "global_publication_monotonicity_required": False,
        "surface_semantics": "hh_website_promoted_slots_allowed_if_exactly_stable",
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()
