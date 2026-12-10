from .channel import resolve_materialization
from .cluster import ClusterPlanInput, ReuseGroup, build_light_reuse_groups
from .dry_run import DryRunItem, DryRunItemState, DryRunReport, run_hh_planning_dry_run
from .hh_verification_adapter import (
    HHPlanningBatch,
    HHPlanningIssue,
    HHRequirementEvidence,
    HHVerificationContract,
    HHVerificationEvidence,
    build_hh_planning_batch,
    current_hh_verification_contract,
    hh_vacancy_id_from_url,
    load_hh_verification_evidence,
)
from .master_adapter import build_master_snapshot
from .models import (
    AdaptationDecision,
    AdaptationOperation,
    AdaptationSpec,
    ApplicationChannel,
    DirectDeliveryMechanics,
    DirectDeliveryMode,
    Fact,
    MasterSnapshot,
    MaterializationArtifact,
    MaterializationPlan,
    OperationType,
    OpportunityInput,
    PipelineOpportunityRecord,
    VerificationResult,
)
from .pipeline_adapter import infer_application_channel, normalize_pipeline_table
from .planner import build_spec, classify_adaptation
from .semantic_planner import (
    MaterialGap,
    SemanticPlan,
    SemanticPlannerError,
    evaluate_semantic_plan,
)
from .variant_resolver import plan_signature
from .verifier import verify_spec

__all__ = [
    "AdaptationDecision",
    "AdaptationOperation",
    "AdaptationSpec",
    "ApplicationChannel",
    "ClusterPlanInput",
    "DirectDeliveryMechanics",
    "DirectDeliveryMode",
    "DryRunItem",
    "DryRunItemState",
    "DryRunReport",
    "Fact",
    "HHPlanningBatch",
    "HHPlanningIssue",
    "HHRequirementEvidence",
    "HHVerificationContract",
    "HHVerificationEvidence",
    "MasterSnapshot",
    "MaterialGap",
    "MaterializationArtifact",
    "MaterializationPlan",
    "OperationType",
    "OpportunityInput",
    "PipelineOpportunityRecord",
    "ReuseGroup",
    "SemanticPlan",
    "SemanticPlannerError",
    "VerificationResult",
    "build_hh_planning_batch",
    "build_light_reuse_groups",
    "build_master_snapshot",
    "build_spec",
    "classify_adaptation",
    "current_hh_verification_contract",
    "evaluate_semantic_plan",
    "hh_vacancy_id_from_url",
    "infer_application_channel",
    "load_hh_verification_evidence",
    "normalize_pipeline_table",
    "plan_signature",
    "resolve_materialization",
    "run_hh_planning_dry_run",
    "verify_spec",
]
