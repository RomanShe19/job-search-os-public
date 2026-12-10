from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from .hashing import stable_hash
from .models import AdaptationDecision, AdaptationSpec, ApplicationChannel


class MaterializationIntentError(ValueError):
    """A zero-write materialization intent could not be derived safely."""


class HHResumeInventoryState(StrEnum):
    ACTIVE = "ACTIVE"
    STALE = "STALE"
    RETIRED = "RETIRED"


class HHMaterializationAction(StrEnum):
    BLOCKED = "BLOCKED"
    REUSE_EXISTING = "REUSE_EXISTING"
    CREATE_REQUIRED = "CREATE_REQUIRED"


class HHMaterializationBlocker(StrEnum):
    STALE_BASE = "STALE_BASE"
    FRESHNESS_EXPIRED = "FRESHNESS_EXPIRED"
    VACANCY_NOT_LIVE = "VACANCY_NOT_LIVE"
    VACANCY_URL_MISMATCH = "VACANCY_URL_MISMATCH"
    COVERAGE_REVIEW_REQUIRED = "COVERAGE_REVIEW_REQUIRED"
    SUBSTANTIVE_REVIEW_REQUIRED = "SUBSTANTIVE_REVIEW_REQUIRED"
    VARIANT_APPROVAL_REQUIRED = "VARIANT_APPROVAL_REQUIRED"
    CONTENT_IDENTITY_REQUIRED = "CONTENT_IDENTITY_REQUIRED"
    INVENTORY_IDENTITY_CONFLICT = "INVENTORY_IDENTITY_CONFLICT"
    INVENTORY_DUPLICATE_CONFLICT = "INVENTORY_DUPLICATE_CONFLICT"


class ReconciliationState(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"
    READBACK_MISMATCH = "READBACK_MISMATCH"
    DUPLICATE_ACTIVE_CONFLICT = "DUPLICATE_ACTIVE_CONFLICT"
    PRIOR_VERIFIED_VERSION_AVAILABLE = "PRIOR_VERIFIED_VERSION_AVAILABLE"


@dataclass(frozen=True)
class HHFreshnessSnapshot:
    vacancy_source_url: str
    checked_at: str
    vacancy_status: str
    within_materialization_ttl: bool
    evidence_digest: str


@dataclass(frozen=True)
class HumanGateSnapshot:
    coverage_review_approved: bool = False
    substantive_review_approved: bool = False
    reusable_variant_approved: bool = False


@dataclass(frozen=True)
class HHResumeInventoryItem:
    hh_resume_id: str
    version_token: str
    artifact_identity_key: str
    master_revision_id: str
    master_content_hash: str
    content_hash: str
    state: HHResumeInventoryState = HHResumeInventoryState.ACTIVE
    submitted_locked: bool = False


@dataclass(frozen=True)
class HHMaterializationIntent:
    schema_version: int
    opportunity_id: str
    spec_id: str
    spec_hash: str
    action: HHMaterializationAction
    blockers: tuple[HHMaterializationBlocker, ...]
    artifact_identity_key: str
    idempotency_key: str
    expected_content_hash: str
    selected_hh_resume_id: str | None
    selected_version_token: str | None
    requires_hh_write: bool
    requires_post_write_readback: bool
    freshness_checked_at: str
    freshness_evidence_digest: str

    @property
    def ready(self) -> bool:
        return not self.blockers and self.action is not HHMaterializationAction.BLOCKED


@dataclass(frozen=True)
class HHResumeReadBack:
    hh_resume_id: str
    version_token: str
    artifact_identity_key: str
    master_revision_id: str
    master_content_hash: str
    content_hash: str


@dataclass(frozen=True)
class ExactResumeVersionProvenance:
    opportunity_id: str
    channel: ApplicationChannel
    hh_resume_id: str
    version_token: str
    artifact_identity_key: str
    spec_id: str
    spec_hash: str
    master_revision_id: str
    master_content_hash: str
    content_hash: str
    captured_at: str


@dataclass(frozen=True)
class ReadBackVerification:
    passed: bool
    errors: tuple[str, ...]
    reconciliation_state: ReconciliationState


@dataclass(frozen=True)
class PipelineResumeLinkIntent:
    opportunity_id: str
    field_name: str
    exact_resume_reference: str


@dataclass(frozen=True)
class ApplicationLogResumeIntent:
    submission_id: str
    opportunity_id: str
    submitted_at: str
    channel: ApplicationChannel
    exact_resume_reference: str
    content_hash: str
    captured_at: str


def _artifact_identity_key(
    spec: AdaptationSpec,
    *,
    plan_signature: str,
    expected_content_hash: str,
    variant_ref: str | None,
    patch_hash: str | None,
    renderer_version: str,
    template_version: str,
) -> str:
    return stable_hash(
        {
            "schema_version": 1,
            "channel": ApplicationChannel.HEADHUNTER.value,
            "master_revision_id": spec.master_revision_id,
            "master_content_hash": spec.master_content_hash,
            "plan_signature": plan_signature,
            "expected_content_hash": expected_content_hash,
            "variant_ref": variant_ref,
            "patch_hash": patch_hash,
            "renderer_version": renderer_version,
            "template_version": template_version,
        }
    )


def _idempotency_key(
    spec: AdaptationSpec,
    *,
    artifact_identity_key: str,
    freshness: HHFreshnessSnapshot,
) -> str:
    return stable_hash(
        {
            "schema_version": 1,
            "opportunity_id": spec.opportunity_id,
            "vacancy_fingerprint": spec.vacancy_fingerprint,
            "artifact_identity_key": artifact_identity_key,
            "freshness_checked_at": freshness.checked_at,
            "freshness_evidence_digest": freshness.evidence_digest,
        }
    )


def _blocked_intent(
    spec: AdaptationSpec,
    *,
    blockers: list[HHMaterializationBlocker],
    freshness: HHFreshnessSnapshot,
    expected_content_hash: str = "",
) -> HHMaterializationIntent:
    return HHMaterializationIntent(
        schema_version=1,
        opportunity_id=spec.opportunity_id,
        spec_id=spec.spec_id,
        spec_hash=spec.spec_hash,
        action=HHMaterializationAction.BLOCKED,
        blockers=tuple(blockers),
        artifact_identity_key="",
        idempotency_key="",
        expected_content_hash=expected_content_hash,
        selected_hh_resume_id=None,
        selected_version_token=None,
        requires_hh_write=False,
        requires_post_write_readback=False,
        freshness_checked_at=freshness.checked_at,
        freshness_evidence_digest=freshness.evidence_digest,
    )


def build_hh_materialization_intent(
    spec: AdaptationSpec,
    *,
    plan_signature: str,
    expected_content_hash: str | None,
    freshness: HHFreshnessSnapshot,
    inventory: tuple[HHResumeInventoryItem, ...],
    human_gates: HumanGateSnapshot,
    current_master_revision_id: str,
    current_master_content_hash: str,
    renderer_version: str,
    template_version: str,
    variant_ref: str | None = None,
    patch_hash: str | None = None,
    coverage_review_required: bool = False,
    reusable_variant_requested: bool = False,
) -> HHMaterializationIntent:
    if spec.application_channel is not ApplicationChannel.HEADHUNTER:
        raise MaterializationIntentError("HH_MATERIALIZATION_REQUIRES_HEADHUNTER_CHANNEL")
    for name, value in {
        "plan_signature": plan_signature,
        "renderer_version": renderer_version,
        "template_version": template_version,
        "current_master_revision_id": current_master_revision_id,
        "current_master_content_hash": current_master_content_hash,
        "freshness.checked_at": freshness.checked_at,
        "freshness.evidence_digest": freshness.evidence_digest,
    }.items():
        if not value.strip():
            raise MaterializationIntentError(f"MATERIALIZATION_INPUT_EMPTY:{name}")

    blockers: list[HHMaterializationBlocker] = []
    if (
        spec.master_revision_id != current_master_revision_id
        or spec.master_content_hash != current_master_content_hash
    ):
        blockers.append(HHMaterializationBlocker.STALE_BASE)
    if freshness.vacancy_source_url != spec.vacancy_source_url:
        blockers.append(HHMaterializationBlocker.VACANCY_URL_MISMATCH)
    if freshness.vacancy_status != "LIVE":
        blockers.append(HHMaterializationBlocker.VACANCY_NOT_LIVE)
    if not freshness.within_materialization_ttl:
        blockers.append(HHMaterializationBlocker.FRESHNESS_EXPIRED)
    if coverage_review_required and not human_gates.coverage_review_approved:
        blockers.append(HHMaterializationBlocker.COVERAGE_REVIEW_REQUIRED)
    if (
        spec.decision is AdaptationDecision.SUBSTANTIVE_ADAPTATION
        and not human_gates.substantive_review_approved
    ):
        blockers.append(HHMaterializationBlocker.SUBSTANTIVE_REVIEW_REQUIRED)
    if (
        (variant_ref is not None or reusable_variant_requested)
        and not human_gates.reusable_variant_approved
    ):
        blockers.append(HHMaterializationBlocker.VARIANT_APPROVAL_REQUIRED)

    normalized_content_hash = (expected_content_hash or "").strip()
    if blockers:
        return _blocked_intent(
            spec,
            blockers=blockers,
            freshness=freshness,
            expected_content_hash=normalized_content_hash,
        )
    if not normalized_content_hash:
        blockers.append(HHMaterializationBlocker.CONTENT_IDENTITY_REQUIRED)
        return _blocked_intent(spec, blockers=blockers, freshness=freshness)

    artifact_key = _artifact_identity_key(
        spec,
        plan_signature=plan_signature,
        expected_content_hash=normalized_content_hash,
        variant_ref=variant_ref,
        patch_hash=patch_hash,
        renderer_version=renderer_version,
        template_version=template_version,
    )
    idempotency_key = _idempotency_key(
        spec,
        artifact_identity_key=artifact_key,
        freshness=freshness,
    )

    same_key = tuple(
        item
        for item in inventory
        if item.state is HHResumeInventoryState.ACTIVE
        and item.artifact_identity_key == artifact_key
    )
    if any(
        item.master_revision_id != spec.master_revision_id
        or item.master_content_hash != spec.master_content_hash
        or item.content_hash != normalized_content_hash
        for item in same_key
    ):
        blockers.append(HHMaterializationBlocker.INVENTORY_IDENTITY_CONFLICT)

    matching = tuple(
        item
        for item in same_key
        if item.master_revision_id == spec.master_revision_id
        and item.master_content_hash == spec.master_content_hash
        and item.content_hash == normalized_content_hash
    )
    if len(matching) > 1:
        blockers.append(HHMaterializationBlocker.INVENTORY_DUPLICATE_CONFLICT)

    if blockers:
        return HHMaterializationIntent(
            schema_version=1,
            opportunity_id=spec.opportunity_id,
            spec_id=spec.spec_id,
            spec_hash=spec.spec_hash,
            action=HHMaterializationAction.BLOCKED,
            blockers=tuple(blockers),
            artifact_identity_key=artifact_key,
            idempotency_key=idempotency_key,
            expected_content_hash=normalized_content_hash,
            selected_hh_resume_id=None,
            selected_version_token=None,
            requires_hh_write=False,
            requires_post_write_readback=False,
            freshness_checked_at=freshness.checked_at,
            freshness_evidence_digest=freshness.evidence_digest,
        )

    if len(matching) == 1:
        action = HHMaterializationAction.REUSE_EXISTING
        selected = matching[0]
    else:
        action = HHMaterializationAction.CREATE_REQUIRED
        selected = None

    return HHMaterializationIntent(
        schema_version=1,
        opportunity_id=spec.opportunity_id,
        spec_id=spec.spec_id,
        spec_hash=spec.spec_hash,
        action=action,
        blockers=(),
        artifact_identity_key=artifact_key,
        idempotency_key=idempotency_key,
        expected_content_hash=normalized_content_hash,
        selected_hh_resume_id=selected.hh_resume_id if selected else None,
        selected_version_token=selected.version_token if selected else None,
        requires_hh_write=action is HHMaterializationAction.CREATE_REQUIRED,
        requires_post_write_readback=True,
        freshness_checked_at=freshness.checked_at,
        freshness_evidence_digest=freshness.evidence_digest,
    )


def verify_hh_resume_readback(
    intent: HHMaterializationIntent,
    *,
    spec: AdaptationSpec,
    readback: HHResumeReadBack,
) -> ReadBackVerification:
    errors: list[str] = []
    if not intent.ready:
        errors.append("INTENT_NOT_READY")
    if readback.artifact_identity_key != intent.artifact_identity_key:
        errors.append("ARTIFACT_IDENTITY_MISMATCH")
    if readback.content_hash != intent.expected_content_hash:
        errors.append("CONTENT_HASH_MISMATCH")
    if readback.master_revision_id != spec.master_revision_id:
        errors.append("MASTER_REVISION_MISMATCH")
    if readback.master_content_hash != spec.master_content_hash:
        errors.append("MASTER_CONTENT_HASH_MISMATCH")
    if intent.action is HHMaterializationAction.REUSE_EXISTING:
        if readback.hh_resume_id != intent.selected_hh_resume_id:
            errors.append("HH_RESUME_ID_MISMATCH")
        if readback.version_token != intent.selected_version_token:
            errors.append("HH_VERSION_TOKEN_MISMATCH")
    if not readback.hh_resume_id.strip() or not readback.version_token.strip():
        errors.append("HH_READBACK_IDENTITY_EMPTY")

    return ReadBackVerification(
        passed=not errors,
        errors=tuple(errors),
        reconciliation_state=(
            ReconciliationState.NOT_REQUIRED
            if not errors
            else ReconciliationState.READBACK_MISMATCH
        ),
    )


def _normalize_exact_event_time(value: str, *, field: str) -> str:
    text = value.strip()
    if not text:
        raise MaterializationIntentError(f"{field}_EMPTY")
    if "T" not in text:
        raise MaterializationIntentError(f"{field}_INVALID")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise MaterializationIntentError(f"{field}_INVALID") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise MaterializationIntentError(f"{field}_OFFSET_REQUIRED")
    return text


def exact_resume_version_provenance(
    intent: HHMaterializationIntent,
    *,
    spec: AdaptationSpec,
    readback: HHResumeReadBack,
    captured_at: str,
) -> ExactResumeVersionProvenance:
    verification = verify_hh_resume_readback(intent, spec=spec, readback=readback)
    if not verification.passed:
        raise MaterializationIntentError(
            "HH_POST_WRITE_READBACK_FAILED:" + ",".join(verification.errors)
        )
    normalized_captured_at = _normalize_exact_event_time(
        captured_at,
        field="PROVENANCE_CAPTURED_AT",
    )
    return ExactResumeVersionProvenance(
        opportunity_id=spec.opportunity_id,
        channel=ApplicationChannel.HEADHUNTER,
        hh_resume_id=readback.hh_resume_id,
        version_token=readback.version_token,
        artifact_identity_key=readback.artifact_identity_key,
        spec_id=spec.spec_id,
        spec_hash=spec.spec_hash,
        master_revision_id=spec.master_revision_id,
        master_content_hash=spec.master_content_hash,
        content_hash=readback.content_hash,
        captured_at=normalized_captured_at,
    )


def _exact_resume_reference(provenance: ExactResumeVersionProvenance) -> str:
    return (
        f"HH_RESUME:{provenance.hh_resume_id}@{provenance.version_token}"
        f"#{provenance.content_hash}"
    )


def build_pipeline_resume_link_intent(
    provenance: ExactResumeVersionProvenance,
) -> PipelineResumeLinkIntent:
    return PipelineResumeLinkIntent(
        opportunity_id=provenance.opportunity_id,
        field_name="Резюме / версия",
        exact_resume_reference=_exact_resume_reference(provenance),
    )


def _normalize_submission_time(value: str) -> str:
    text = value.strip()
    if not text:
        raise MaterializationIntentError("APPLICATION_LOG_SUBMITTED_AT_EMPTY")
    if len(text) == 10:
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise MaterializationIntentError("APPLICATION_LOG_SUBMITTED_AT_INVALID") from exc
        return text
    try:
        return _normalize_exact_event_time(
            text,
            field="APPLICATION_LOG_SUBMITTED_AT",
        )
    except MaterializationIntentError:
        raise


def build_application_log_resume_intent(
    provenance: ExactResumeVersionProvenance,
    *,
    submission_id: str,
    submitted_at: str,
) -> ApplicationLogResumeIntent:
    normalized_submission_id = submission_id.strip()
    if not normalized_submission_id:
        raise MaterializationIntentError("APPLICATION_LOG_SUBMISSION_ID_EMPTY")
    normalized_submitted_at = _normalize_submission_time(submitted_at)
    return ApplicationLogResumeIntent(
        submission_id=normalized_submission_id,
        opportunity_id=provenance.opportunity_id,
        submitted_at=normalized_submitted_at,
        channel=provenance.channel,
        exact_resume_reference=_exact_resume_reference(provenance),
        content_hash=provenance.content_hash,
        captured_at=provenance.captured_at,
    )


def reconciliation_state_for_conflict(
    *,
    duplicate_active_artifacts: bool,
    prior_verified_version_available: bool,
) -> ReconciliationState:
    if duplicate_active_artifacts:
        return ReconciliationState.DUPLICATE_ACTIVE_CONFLICT
    if prior_verified_version_available:
        return ReconciliationState.PRIOR_VERIFIED_VERSION_AVAILABLE
    return ReconciliationState.NOT_REQUIRED


__all__ = [
    "ApplicationLogResumeIntent",
    "ExactResumeVersionProvenance",
    "HHFreshnessSnapshot",
    "HHMaterializationAction",
    "HHMaterializationBlocker",
    "HHMaterializationIntent",
    "HHResumeInventoryItem",
    "HHResumeInventoryState",
    "HHResumeReadBack",
    "HumanGateSnapshot",
    "MaterializationIntentError",
    "PipelineResumeLinkIntent",
    "ReadBackVerification",
    "ReconciliationState",
    "build_application_log_resume_intent",
    "build_hh_materialization_intent",
    "build_pipeline_resume_link_intent",
    "exact_resume_version_provenance",
    "reconciliation_state_for_conflict",
    "verify_hh_resume_readback",
]
