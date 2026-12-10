from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable, Sequence

from .cluster import ClusterPlanInput, ReuseGroup, build_light_reuse_groups
from .errors import DryRunError, HHVerificationAdapterError
from .hashing import stable_hash
from .hh_verification_adapter import (
    HHPlanningBatch,
    HHPlanningIssue,
    HHVerificationEvidence,
    build_hh_planning_batch,
    hh_vacancy_id_from_url,
)
from .models import (
    AdaptationDecision,
    AdaptationSpec,
    ApplicationChannel,
    MasterSnapshot,
    OpportunityInput,
    PipelineOpportunityRecord,
    VerificationResult,
)
from .planner import build_spec
from .semantic_planner import (
    ADAPTER_REF as PLANNER_ADAPTER_REF,
    CONTRACT_DIGEST as PLANNER_CONTRACT_DIGEST,
    MaterialGap,
    SemanticPlan,
    SemanticPlannerError,
    evaluate_semantic_plan,
)
from .variant_resolver import plan_signature
from .verifier import verify_spec


class DryRunItemState(StrEnum):
    PLANNED = "PLANNED"
    PLANNER_FAILED = "PLANNER_FAILED"
    SPEC_FAILED = "SPEC_FAILED"


@dataclass(frozen=True)
class DryRunItem:
    opportunity_id: str
    vacancy_id: str
    state: DryRunItemState
    source_cv_adaptation: str
    runtime_decision: AdaptationDecision | None
    spec: AdaptationSpec | None
    verification: VerificationResult | None
    plan_signature: str | None
    material_gaps: tuple[MaterialGap, ...]
    source_issues: tuple[str, ...]
    planner_error: str | None
    planner_metadata: dict[str, object]


@dataclass(frozen=True)
class DryRunReport:
    schema_version: int
    write_mode: str
    external_write_count: int
    context_hash: str
    priority: str
    required_stage: str
    candidate_count: int
    blocking_issue_count: int
    unidentified_blocking_issue_count: int
    summary: dict[str, int]
    issues: tuple[HHPlanningIssue, ...]
    items: tuple[DryRunItem, ...]
    reuse_groups: tuple[ReuseGroup, ...]


PlannerCallable = Callable[
    [OpportunityInput, HHVerificationEvidence, MasterSnapshot],
    tuple[SemanticPlan, dict[str, object]],
]

_SAFE_METADATA_KEYS = frozenset(
    {
        "runtime_version",
        "model",
        "model_identity",
        "reasoning",
        "adapter_ref",
        "contract_digest",
        "input_bytes",
        "elapsed_ms",
        "tools_used",
        "cost_usd",
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
    }
)
_SYSTEMIC_PLANNER_PREFIXES = (
    "PLANNER_CODEX_",
    "PLANNER_RUNTIME_",
    "PLANNER_HH_RUNTIME_",
)


def run_hh_planning_dry_run(
    pipeline_records: Sequence[PipelineOpportunityRecord],
    verification_evidence: Sequence[HHVerificationEvidence],
    master: MasterSnapshot,
    *,
    planner: PlannerCallable = evaluate_semantic_plan,
    priority: str = "P1",
    required_stage: str = "К отклику",
    max_candidates: int = 100,
) -> DryRunReport:
    """Plan one bounded HH cohort without external mutations.

    Identity collisions are fatal before model calls. Item-level semantic planning
    failures are isolated; runtime/contract failures trip the batch circuit breaker.
    """
    if max_candidates <= 0:
        raise DryRunError("DRY_RUN_MAX_CANDIDATES_INVALID")

    candidates = tuple(
        record
        for record in pipeline_records
        if record.priority.strip().casefold() == priority.strip().casefold()
        and record.application_channel is ApplicationChannel.HEADHUNTER
    )
    if len(candidates) > max_candidates:
        raise DryRunError(
            f"DRY_RUN_CANDIDATE_LIMIT_EXCEEDED:{len(candidates)}>{max_candidates}"
        )
    _assert_unique_pipeline_identities(candidates)

    batch = build_hh_planning_batch(
        pipeline_records,
        verification_evidence,
        priority=priority,
        required_stage=required_stage,
    )
    context_hash = _input_context_hash(
        candidates=candidates,
        batch=batch,
        master=master,
        priority=priority,
        required_stage=required_stage,
    )
    issues_by_opportunity: dict[str, list[str]] = {}
    for issue in batch.issues:
        if issue.opportunity_id:
            issues_by_opportunity.setdefault(issue.opportunity_id, []).append(issue.code)

    items: list[DryRunItem] = []
    cluster_inputs: list[ClusterPlanInput] = []
    for opportunity in sorted(batch.opportunities, key=lambda item: item.opportunity_id):
        evidence = batch.evidence_by_opportunity.get(opportunity.opportunity_id)
        if evidence is None:
            raise DryRunError(
                f"DRY_RUN_EVIDENCE_MAP_INCOMPLETE:{opportunity.opportunity_id}"
            )
        try:
            semantic_plan, metadata = planner(opportunity, evidence, master)
        except SemanticPlannerError as exc:
            code = str(exc)
            if _is_systemic_planner_failure(code):
                raise DryRunError(f"DRY_RUN_SYSTEMIC_PLANNER_FAILURE:{code}") from exc
            items.append(
                DryRunItem(
                    opportunity_id=opportunity.opportunity_id,
                    vacancy_id=evidence.vacancy_id,
                    state=DryRunItemState.PLANNER_FAILED,
                    source_cv_adaptation=evidence.cv_adaptation or "",
                    runtime_decision=None,
                    spec=None,
                    verification=None,
                    plan_signature=None,
                    material_gaps=(),
                    source_issues=tuple(issues_by_opportunity.get(opportunity.opportunity_id, ())),
                    planner_error=code,
                    planner_metadata={},
                )
            )
            continue

        safe_metadata = _sanitize_metadata(metadata)
        spec = build_spec(
            opportunity,
            master,
            semantic_plan.operations,
            decision=semantic_plan.decision,
        )
        verification = verify_spec(spec, master)
        state = (
            DryRunItemState.PLANNED if verification.passed else DryRunItemState.SPEC_FAILED
        )
        signature = plan_signature(spec) if verification.passed else None
        item = DryRunItem(
            opportunity_id=opportunity.opportunity_id,
            vacancy_id=evidence.vacancy_id,
            state=state,
            source_cv_adaptation=evidence.cv_adaptation or "",
            runtime_decision=semantic_plan.decision,
            spec=spec,
            verification=verification,
            plan_signature=signature,
            material_gaps=semantic_plan.material_gaps,
            source_issues=tuple(issues_by_opportunity.get(opportunity.opportunity_id, ())),
            planner_error=None,
            planner_metadata=safe_metadata,
        )
        items.append(item)
        if verification.passed:
            cluster_inputs.append(
                ClusterPlanInput(
                    opportunity_id=opportunity.opportunity_id,
                    spec=spec,
                    has_material_or_unknown_gap=semantic_plan.has_material_or_unknown_gap,
                    review_reasons=verification.review_reasons,
                )
            )

    groups = build_light_reuse_groups(cluster_inputs)
    summary = _summarize(items, batch.issues, groups)
    return DryRunReport(
        schema_version=1,
        write_mode="READ_ONLY",
        external_write_count=0,
        context_hash=context_hash,
        priority=priority,
        required_stage=required_stage,
        candidate_count=len(candidates),
        blocking_issue_count=sum(1 for issue in batch.issues if issue.blocking),
        unidentified_blocking_issue_count=sum(
            1 for issue in batch.issues if issue.blocking and not issue.opportunity_id
        ),
        summary=summary,
        issues=batch.issues,
        items=tuple(items),
        reuse_groups=groups,
    )


def _assert_unique_pipeline_identities(
    candidates: Sequence[PipelineOpportunityRecord],
) -> None:
    opportunity_counts = Counter(
        record.opportunity_id.strip() for record in candidates if record.opportunity_id.strip()
    )
    duplicate_opportunities = sorted(
        opportunity_id
        for opportunity_id, count in opportunity_counts.items()
        if count > 1
    )
    if duplicate_opportunities:
        raise DryRunError(
            "DRY_RUN_DUPLICATE_OPPORTUNITY_ID:" + ",".join(duplicate_opportunities)
        )

    vacancy_owners: dict[str, set[str]] = {}
    for record in candidates:
        if not record.vacancy_url.strip() or not record.opportunity_id.strip():
            continue
        try:
            vacancy_id = hh_vacancy_id_from_url(record.vacancy_url)
        except HHVerificationAdapterError:
            # The HH adapter emits the stable per-item URL blocker. This preflight
            # is only responsible for identities that can be resolved exactly.
            continue
        vacancy_owners.setdefault(vacancy_id, set()).add(record.opportunity_id.strip())
    duplicate_vacancies = sorted(
        vacancy_id for vacancy_id, owners in vacancy_owners.items() if len(owners) > 1
    )
    if duplicate_vacancies:
        raise DryRunError(
            "DRY_RUN_DUPLICATE_HH_VACANCY_ID:" + ",".join(duplicate_vacancies)
        )


def _input_context_hash(
    *,
    candidates: Sequence[PipelineOpportunityRecord],
    batch: HHPlanningBatch,
    master: MasterSnapshot,
    priority: str,
    required_stage: str,
) -> str:
    pipeline_context = [
        {
            "opportunity_id": record.opportunity_id,
            "vacancy_url": record.vacancy_url,
            "vacancy_status": record.vacancy_status,
            "fit_decision": record.fit_decision,
            "adaptation_label": record.adaptation_label,
            "resume_version": record.resume_version,
            "stage": record.stage,
            "blockers": list(record.blockers),
        }
        for record in sorted(
            candidates,
            key=lambda item: (item.opportunity_id, item.vacancy_url, item.row_number),
        )
    ]
    evidence_context = []
    for opportunity in sorted(batch.opportunities, key=lambda item: item.opportunity_id):
        evidence = batch.evidence_by_opportunity.get(opportunity.opportunity_id)
        if evidence is None:
            raise DryRunError(
                f"DRY_RUN_EVIDENCE_MAP_INCOMPLETE:{opportunity.opportunity_id}"
            )
        evidence_context.append(
            {
                "opportunity_id": opportunity.opportunity_id,
                "vacancy_id": evidence.vacancy_id,
                "verification_id": evidence.verification_id,
                "evidence_digest": evidence.evidence_digest,
                "verified_at": evidence.verified_at,
                "source_cv_adaptation": evidence.cv_adaptation,
            }
        )
    issue_context = [
        {
            "opportunity_id": issue.opportunity_id,
            "code": issue.code,
            "blocking": issue.blocking,
            "detail": issue.detail,
        }
        for issue in sorted(
            batch.issues,
            key=lambda item: (item.opportunity_id, item.code, item.detail),
        )
    ]
    return stable_hash(
        {
            "master_doc_id": master.master_doc_id,
            "master_revision_id": master.master_revision_id,
            "master_content_hash": master.master_content_hash,
            "priority": priority,
            "required_stage": required_stage,
            "pipeline_candidates": pipeline_context,
            "accepted_evidence": evidence_context,
            "issues": issue_context,
        }
    )


def _sanitize_metadata(metadata: dict[str, object]) -> dict[str, object]:
    if not isinstance(metadata, dict):
        raise DryRunError("DRY_RUN_PLANNER_METADATA_INVALID")
    if (
        metadata.get("adapter_ref") != PLANNER_ADAPTER_REF
        or metadata.get("contract_digest") != PLANNER_CONTRACT_DIGEST
        or metadata.get("tools_used") != 0
    ):
        raise DryRunError("DRY_RUN_PLANNER_METADATA_CONTRACT_MISMATCH")
    return {
        key: metadata[key]
        for key in sorted(_SAFE_METADATA_KEYS)
        if key in metadata
    }


def _is_systemic_planner_failure(code: str) -> bool:
    return any(code.startswith(prefix) for prefix in _SYSTEMIC_PLANNER_PREFIXES)


def _summarize(
    items: Sequence[DryRunItem],
    issues: Sequence[HHPlanningIssue],
    groups: Sequence[ReuseGroup],
) -> dict[str, int]:
    states = Counter(item.state.value for item in items)
    decisions = Counter(
        item.runtime_decision.value
        for item in items
        if item.runtime_decision is not None and item.state is DryRunItemState.PLANNED
    )
    return {
        "planned": states.get(DryRunItemState.PLANNED.value, 0),
        "planner_failed": states.get(DryRunItemState.PLANNER_FAILED.value, 0),
        "spec_failed": states.get(DryRunItemState.SPEC_FAILED.value, 0),
        "blocking_issues": sum(1 for issue in issues if issue.blocking),
        "nonblocking_issues": sum(1 for issue in issues if not issue.blocking),
        "master_sufficient": decisions.get(AdaptationDecision.MASTER_SUFFICIENT.value, 0),
        "light": decisions.get(AdaptationDecision.LIGHT_ADAPTATION.value, 0),
        "substantive": decisions.get(AdaptationDecision.SUBSTANTIVE_ADAPTATION.value, 0),
        "reuse_groups": len(groups),
        "eligible_variant_proposals": sum(
            1 for group in groups if group.eligible_for_variant_proposal
        ),
    }


__all__ = [
    "DryRunItem",
    "DryRunItemState",
    "DryRunReport",
    "run_hh_planning_dry_run",
]
