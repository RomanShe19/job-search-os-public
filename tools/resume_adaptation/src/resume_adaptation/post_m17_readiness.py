from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

from .input_json import operations_from_json
from .models import AdaptationDecision, AdaptationSpec, ApplicationChannel, MasterSnapshot
from .presentation_semantics import assess_presentation_projection
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

M18_POST_M17_READINESS_CONTRACT_REF = "post-m17-current-readiness-v1"
_M11_CONTRACT_REF = "effective-materialization-readiness-v1"
_M17_CONTRACT_REF = "current-hh-plan-reconciliation-v1"
_M17_GUARD_CONTRACT_REF = "current-hh-plan-reuse-semantic-input-guard-v1"


class PostM17ReadinessError(ValueError):
    """Accepted M17 current planning cannot be integrated safely."""


class PostM17ReadinessBlocker(StrEnum):
    CURRENT_NOT_PLANNABLE = "CURRENT_NOT_PLANNABLE"
    CURRENT_COVERAGE_REVIEW_REQUIRED = "CURRENT_COVERAGE_REVIEW_REQUIRED"
    HH_NATIVE_CONTENT_IDENTITY_UNPROVEN = "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"
    HH_INVENTORY_VERSION_IDENTITY_UNPROVEN = "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN"
    HH_WRITE_SURFACE_UNPROVEN = "HH_WRITE_SURFACE_UNPROVEN"
    HH_POST_WRITE_READBACK_UNPROVEN = "HH_POST_WRITE_READBACK_UNPROVEN"


@dataclass(frozen=True)
class PostM17ReadinessItem:
    opportunity_id: str
    current_plan_origin: str
    baseline_effective_spec_id: str
    baseline_effective_spec_hash: str
    baseline_effective_plan_signature: str
    current_effective_spec_id: str | None
    current_effective_spec_hash: str | None
    current_effective_plan_signature: str | None
    current_evidence_digest: str
    current_freshness_state: str
    current_planning_state: str
    current_coverage_gate_state: str
    current_source_projection_state: str
    current_source_projection_hash: str | None
    native_content_identity_state: str
    expected_content_hash: None
    inventory_version_identity_state: str
    write_surface_state: str
    post_write_readback_state: str
    authorization_state: str
    blockers: tuple[PostM17ReadinessBlocker, ...]
    external_write_count: int = 0
    pipeline_write_count: int = 0
    hh_mutation_count: int = 0
    materialization_authority: bool = False
    mutation_authority: bool = False

    @property
    def current_planning_ready(self) -> bool:
        return self.current_effective_spec_id is not None

    @property
    def current_source_projection_ready(self) -> bool:
        return self.current_source_projection_hash is not None


def _required_text(mapping: Mapping[str, Any], name: str, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise PostM17ReadinessError(f"{code}:{name}")
    return value.strip()


def _list_of_text(mapping: Mapping[str, Any], name: str, code: str) -> tuple[str, ...]:
    value = mapping.get(name)
    if not isinstance(value, list):
        raise PostM17ReadinessError(f"{code}:{name}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PostM17ReadinessError(f"{code}:{name}")
        output.append(item.strip())
    if len(output) != len(set(output)):
        raise PostM17ReadinessError(f"{code}_DUPLICATE:{name}")
    return tuple(output)


def _validate_zero_write_report(
    report: Mapping[str, Any], *, contract: str, code: str
) -> None:
    expected = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": contract,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
    }
    for name, value in expected.items():
        if report.get(name) != value:
            raise PostM17ReadinessError(f"{code}_{name.upper()}_INVALID")
    for name, value in (
        ("pipeline_write_count", 0),
        ("hh_mutation_count", 0),
        ("mutation_authority", False),
    ):
        if name in report and report.get(name) != value:
            raise PostM17ReadinessError(f"{code}_{name.upper()}_INVALID")


def _index_items(report: Mapping[str, Any], code: str) -> dict[str, Mapping[str, Any]]:
    raw_items = report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise PostM17ReadinessError(f"{code}_ITEMS_INVALID")
    output: dict[str, Mapping[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            raise PostM17ReadinessError(f"{code}_ITEM_INVALID")
        opportunity_id = _required_text(raw, "opportunity_id", f"{code}_IDENTITY_INVALID")
        if opportunity_id in output:
            raise PostM17ReadinessError(f"{code}_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        output[opportunity_id] = raw
    return output


def _baseline_identity(
    opportunity_id: str,
    m11_item: Mapping[str, Any],
    m17_item: Mapping[str, Any],
) -> tuple[str, str, str]:
    values = (
        _required_text(
            m17_item, "baseline_effective_spec_id", "M18_BASELINE_IDENTITY_INVALID"
        ),
        _required_text(
            m17_item, "baseline_effective_spec_hash", "M18_BASELINE_IDENTITY_INVALID"
        ),
        _required_text(
            m17_item,
            "baseline_effective_plan_signature",
            "M18_BASELINE_IDENTITY_INVALID",
        ),
    )
    expected = (
        m11_item.get("effective_spec_id"),
        m11_item.get("effective_spec_hash"),
        m11_item.get("effective_plan_signature"),
    )
    if values != expected:
        raise PostM17ReadinessError(f"M18_M11_IDENTITY_DRIFT:{opportunity_id}")
    return values


def _spec_from_mapping(raw: Mapping[str, Any]) -> AdaptationSpec:
    operations_raw = raw.get("operations")
    if not isinstance(operations_raw, list):
        raise PostM17ReadinessError("M18_REPLACEMENT_SPEC_OPERATIONS_INVALID")
    try:
        spec = AdaptationSpec(
            schema_version=int(raw.get("schema_version")),
            spec_id=_required_text(raw, "spec_id", "M18_REPLACEMENT_SPEC_INVALID"),
            opportunity_id=_required_text(
                raw, "opportunity_id", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            vacancy_fingerprint=_required_text(
                raw, "vacancy_fingerprint", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            vacancy_source_url=_required_text(
                raw, "vacancy_source_url", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            vacancy_evidence_checked_at=_required_text(
                raw, "vacancy_evidence_checked_at", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            application_channel=ApplicationChannel(
                _required_text(raw, "application_channel", "M18_REPLACEMENT_SPEC_INVALID")
            ),
            master_doc_id=_required_text(
                raw, "master_doc_id", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            master_revision_id=_required_text(
                raw, "master_revision_id", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            master_content_hash=_required_text(
                raw, "master_content_hash", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            decision=AdaptationDecision(
                _required_text(raw, "decision", "M18_REPLACEMENT_SPEC_INVALID")
            ),
            operations=operations_from_json(operations_raw),
            vacancy_protected_terms=_list_of_text(
                raw,
                "vacancy_protected_terms",
                "M18_REPLACEMENT_SPEC_PROTECTED_TERMS_INVALID",
            ),
            planner_runtime_version=_required_text(
                raw, "planner_runtime_version", "M18_REPLACEMENT_SPEC_INVALID"
            ),
            spec_hash=_required_text(raw, "spec_hash", "M18_REPLACEMENT_SPEC_INVALID"),
        )
    except (TypeError, ValueError) as exc:
        raise PostM17ReadinessError("M18_REPLACEMENT_SPEC_INVALID") from exc
    try:
        assert_spec_identity(spec)
    except SpecIdentityError as exc:
        raise PostM17ReadinessError(f"M18_REPLACEMENT_SPEC_IDENTITY_FAILED:{exc}") from exc
    return spec


def _validate_m17_pair(
    safe: Mapping[str, Any], private: Mapping[str, Any]
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    for report, code in ((safe, "M18_M17_SAFE"), (private, "M18_M17_PRIVATE")):
        _validate_zero_write_report(report, contract=_M17_CONTRACT_REF, code=code)
    for name in (
        "source_m11_report_sha256",
        "source_m1_report_sha256",
        "target_count",
        "live_unchanged_reused_count",
        "live_changed_count",
        "live_changed_replanned_count",
        "live_changed_not_plannable_count",
        "terminal_count",
        "current_planning_ready_count",
        "replacement_review_required_count",
        "replacement_no_review_required_count",
    ):
        if safe.get(name) != private.get(name):
            raise PostM17ReadinessError(f"M18_M17_REPORT_PAIR_DRIFT:{name}")

    safe_items = _index_items(safe, "M18_M17_SAFE")
    private_items = _index_items(private, "M18_M17_PRIVATE")
    if set(safe_items) != set(private_items):
        raise PostM17ReadinessError("M18_M17_REPORT_PAIR_COHORT_DRIFT")
    if safe.get("target_count") != len(safe_items):
        raise PostM17ReadinessError("M18_M17_TARGET_COUNT_DRIFT")

    for opportunity_id, safe_item in safe_items.items():
        private_item = private_items[opportunity_id]
        for name in (
            "state",
            "baseline_effective_spec_id",
            "baseline_effective_spec_hash",
            "baseline_effective_plan_signature",
            "baseline_evidence_digest",
            "fresh_evidence_digest",
            "fresh_checked_at",
            "replacement_plan_signature",
            "coverage_review_reasons",
        ):
            if safe_item.get(name) != private_item.get(name):
                raise PostM17ReadinessError(
                    f"M18_M17_REPORT_PAIR_ITEM_DRIFT:{opportunity_id}:{name}"
                )
        replacement = private_item.get("replacement_spec")
        replacement_id = None
        if replacement is not None:
            if not isinstance(replacement, Mapping):
                raise PostM17ReadinessError(f"M18_REPLACEMENT_SPEC_INVALID:{opportunity_id}")
            replacement_id = replacement.get("spec_id")
        if safe_item.get("replacement_spec_id") != replacement_id:
            raise PostM17ReadinessError(
                f"M18_M17_REPORT_PAIR_ITEM_DRIFT:{opportunity_id}:replacement_spec_id"
            )
    return safe_items, private_items


def _validate_guard(guard: Mapping[str, Any], reused_ids: set[str]) -> None:
    _validate_zero_write_report(
        guard,
        contract=_M17_GUARD_CONTRACT_REF,
        code="M18_M17_GUARD",
    )
    if guard.get("reused_semantic_input_drift_count") != 0:
        raise PostM17ReadinessError("M18_M17_GUARD_DRIFT_PRESENT")
    proven = guard.get("reused_semantic_input_proven_count")
    ids = guard.get("opportunity_ids")
    if isinstance(proven, bool) or not isinstance(proven, int):
        raise PostM17ReadinessError("M18_M17_GUARD_COUNT_INVALID")
    if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
        raise PostM17ReadinessError("M18_M17_GUARD_IDS_INVALID")
    if len(ids) != len(set(ids)) or proven != len(ids) or set(ids) != reused_ids:
        raise PostM17ReadinessError("M18_M17_GUARD_COHORT_MISMATCH")


def _universal_blockers() -> tuple[PostM17ReadinessBlocker, ...]:
    return (
        PostM17ReadinessBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN,
        PostM17ReadinessBlocker.HH_INVENTORY_VERSION_IDENTITY_UNPROVEN,
        PostM17ReadinessBlocker.HH_WRITE_SURFACE_UNPROVEN,
        PostM17ReadinessBlocker.HH_POST_WRITE_READBACK_UNPROVEN,
    )


def _reused_item(
    opportunity_id: str,
    m11_item: Mapping[str, Any],
    m17_item: Mapping[str, Any],
) -> PostM17ReadinessItem:
    baseline_id, baseline_hash, baseline_signature = _baseline_identity(
        opportunity_id, m11_item, m17_item
    )
    coverage_state = _required_text(
        m11_item, "coverage_gate_state", "M18_REUSED_COVERAGE_STATE_INVALID"
    )
    if coverage_state not in {"SATISFIED", "NOT_REQUIRED"}:
        raise PostM17ReadinessError(f"M18_REUSED_COVERAGE_NOT_CLEAR:{opportunity_id}")
    projection_hash = _required_text(
        m11_item, "source_projection_hash", "M18_REUSED_PROJECTION_INVALID"
    )
    return PostM17ReadinessItem(
        opportunity_id=opportunity_id,
        current_plan_origin="M17_REUSED_ACCEPTED_M11",
        baseline_effective_spec_id=baseline_id,
        baseline_effective_spec_hash=baseline_hash,
        baseline_effective_plan_signature=baseline_signature,
        current_effective_spec_id=baseline_id,
        current_effective_spec_hash=baseline_hash,
        current_effective_plan_signature=baseline_signature,
        current_evidence_digest=_required_text(
            m17_item, "fresh_evidence_digest", "M18_CURRENT_EVIDENCE_INVALID"
        ),
        current_freshness_state="PROVEN_BY_ACCEPTED_M17",
        current_planning_state="READY_REUSED",
        current_coverage_gate_state=coverage_state,
        current_source_projection_state="INHERITED_ACCEPTED_M11",
        current_source_projection_hash=projection_hash,
        native_content_identity_state="UNPROVEN_CURRENT_PLAN",
        expected_content_hash=None,
        inventory_version_identity_state="UNPROVEN_M4_BLOCKED",
        write_surface_state="UNPROVEN",
        post_write_readback_state="UNPROVEN",
        authorization_state="BLOCKED",
        blockers=_universal_blockers(),
    )


def _validate_replan_evidence(
    opportunity_id: str,
    m17_item: Mapping[str, Any],
    spec: AdaptationSpec,
) -> str:
    current_evidence = m17_item.get("current_evidence")
    if not isinstance(current_evidence, Mapping):
        raise PostM17ReadinessError(f"M18_CURRENT_EVIDENCE_MISSING:{opportunity_id}")
    fresh_digest = _required_text(
        m17_item, "fresh_evidence_digest", "M18_CURRENT_EVIDENCE_INVALID"
    )
    fresh_checked_at = _required_text(
        m17_item, "fresh_checked_at", "M18_CURRENT_EVIDENCE_INVALID"
    )
    if current_evidence.get("evidence_digest") != fresh_digest:
        raise PostM17ReadinessError(f"M18_REPLAN_EVIDENCE_DRIFT:{opportunity_id}")
    if current_evidence.get("verified_at") not in (None, fresh_checked_at):
        raise PostM17ReadinessError(f"M18_REPLAN_EVIDENCE_TIMESTAMP_DRIFT:{opportunity_id}")
    if spec.vacancy_fingerprint != fresh_digest:
        raise PostM17ReadinessError(f"M18_REPLAN_SPEC_EVIDENCE_DRIFT:{opportunity_id}")
    if spec.vacancy_evidence_checked_at != fresh_checked_at:
        raise PostM17ReadinessError(f"M18_REPLAN_SPEC_TIMESTAMP_DRIFT:{opportunity_id}")
    return fresh_digest


def _replanned_item(
    opportunity_id: str,
    m11_item: Mapping[str, Any],
    m17_item: Mapping[str, Any],
    master: MasterSnapshot,
) -> PostM17ReadinessItem:
    baseline_id, baseline_hash, baseline_signature = _baseline_identity(
        opportunity_id, m11_item, m17_item
    )
    replacement_raw = m17_item.get("replacement_spec")
    verification_raw = m17_item.get("replacement_verification")
    if not isinstance(replacement_raw, Mapping) or not isinstance(verification_raw, Mapping):
        raise PostM17ReadinessError(f"M18_REPLAN_ARTIFACT_MISSING:{opportunity_id}")
    spec = _spec_from_mapping(replacement_raw)
    if spec.opportunity_id != opportunity_id:
        raise PostM17ReadinessError(f"M18_REPLAN_OPPORTUNITY_MISMATCH:{opportunity_id}")
    if spec.application_channel is not ApplicationChannel.HEADHUNTER:
        raise PostM17ReadinessError(f"M18_REPLAN_CHANNEL_INVALID:{opportunity_id}")
    if verification_raw.get("passed") is not True or verification_raw.get("errors") not in (
        [],
        (),
    ):
        raise PostM17ReadinessError(f"M18_REPLAN_VERIFICATION_INVALID:{opportunity_id}")
    verification = verify_spec(spec, master)
    if not verification.passed:
        raise PostM17ReadinessError(f"M18_REPLAN_VERIFICATION_FAILED:{opportunity_id}")
    signature = plan_signature(spec)
    if signature != m17_item.get("replacement_plan_signature"):
        raise PostM17ReadinessError(f"M18_REPLAN_SIGNATURE_DRIFT:{opportunity_id}")
    fresh_digest = _validate_replan_evidence(opportunity_id, m17_item, spec)

    reasons = _list_of_text(
        m17_item,
        "coverage_review_reasons",
        "M18_REPLAN_REVIEW_REASONS_INVALID",
    )
    if tuple(verification.review_reasons) != reasons:
        raise PostM17ReadinessError(f"M18_REPLAN_REVIEW_REASON_DRIFT:{opportunity_id}")
    blockers = list(_universal_blockers())
    projection_hash: str | None = None
    if reasons:
        coverage_state = "REVIEW_REQUIRED"
        projection_state = "PENDING_CURRENT_COVERAGE_REVIEW"
        blockers.insert(0, PostM17ReadinessBlocker.CURRENT_COVERAGE_REVIEW_REQUIRED)
    else:
        coverage_state = "NOT_REQUIRED"
        projection = assess_presentation_projection(
            spec,
            master,
            coverage_approval_bound=False,
        )
        if projection.spec_hash != spec.spec_hash or projection.plan_signature != signature:
            raise PostM17ReadinessError(f"M18_REPLAN_PROJECTION_IDENTITY_DRIFT:{opportunity_id}")
        projection_state = "PROVEN_CURRENT_REPLAN"
        projection_hash = projection.projection_hash

    return PostM17ReadinessItem(
        opportunity_id=opportunity_id,
        current_plan_origin="M17_REPLANNED",
        baseline_effective_spec_id=baseline_id,
        baseline_effective_spec_hash=baseline_hash,
        baseline_effective_plan_signature=baseline_signature,
        current_effective_spec_id=spec.spec_id,
        current_effective_spec_hash=spec.spec_hash,
        current_effective_plan_signature=signature,
        current_evidence_digest=fresh_digest,
        current_freshness_state="PROVEN_BY_ACCEPTED_M17",
        current_planning_state="READY_REPLANNED",
        current_coverage_gate_state=coverage_state,
        current_source_projection_state=projection_state,
        current_source_projection_hash=projection_hash,
        native_content_identity_state="UNPROVEN_CURRENT_PLAN",
        expected_content_hash=None,
        inventory_version_identity_state="UNPROVEN_M4_BLOCKED",
        write_surface_state="UNPROVEN",
        post_write_readback_state="UNPROVEN",
        authorization_state="BLOCKED",
        blockers=tuple(blockers),
    )


def _not_plannable_item(
    opportunity_id: str,
    m11_item: Mapping[str, Any],
    m17_item: Mapping[str, Any],
) -> PostM17ReadinessItem:
    baseline_id, baseline_hash, baseline_signature = _baseline_identity(
        opportunity_id, m11_item, m17_item
    )
    if m17_item.get("replacement_spec") is not None or m17_item.get(
        "replacement_plan_signature"
    ) is not None:
        raise PostM17ReadinessError(f"M18_NOT_PLANNABLE_REPLACEMENT_PRESENT:{opportunity_id}")
    current_evidence = m17_item.get("current_evidence")
    if not isinstance(current_evidence, Mapping):
        raise PostM17ReadinessError(f"M18_CURRENT_EVIDENCE_MISSING:{opportunity_id}")
    fresh_digest = _required_text(
        m17_item, "fresh_evidence_digest", "M18_CURRENT_EVIDENCE_INVALID"
    )
    if current_evidence.get("evidence_digest") != fresh_digest:
        raise PostM17ReadinessError(f"M18_NOT_PLANNABLE_EVIDENCE_DRIFT:{opportunity_id}")
    return PostM17ReadinessItem(
        opportunity_id=opportunity_id,
        current_plan_origin="NONE_CURRENT_NOT_PLANNABLE",
        baseline_effective_spec_id=baseline_id,
        baseline_effective_spec_hash=baseline_hash,
        baseline_effective_plan_signature=baseline_signature,
        current_effective_spec_id=None,
        current_effective_spec_hash=None,
        current_effective_plan_signature=None,
        current_evidence_digest=fresh_digest,
        current_freshness_state="PROVEN_BY_ACCEPTED_M17",
        current_planning_state="BLOCKED_NOT_PLANNABLE",
        current_coverage_gate_state="NOT_APPLICABLE",
        current_source_projection_state="NOT_APPLICABLE_CURRENT_NOT_PLANNABLE",
        current_source_projection_hash=None,
        native_content_identity_state="NOT_APPLICABLE_NO_CURRENT_PLAN",
        expected_content_hash=None,
        inventory_version_identity_state="NOT_APPLICABLE_NO_CURRENT_PLAN",
        write_surface_state="NOT_APPLICABLE_NO_CURRENT_PLAN",
        post_write_readback_state="NOT_APPLICABLE_NO_CURRENT_PLAN",
        authorization_state="BLOCKED",
        blockers=(PostM17ReadinessBlocker.CURRENT_NOT_PLANNABLE,),
    )


def build_post_m17_readiness_ledger(
    m11_report: Mapping[str, Any],
    m17_safe_report: Mapping[str, Any],
    m17_private_report: Mapping[str, Any],
    m17_guard_report: Mapping[str, Any],
    master: MasterSnapshot,
) -> tuple[PostM17ReadinessItem, ...]:
    """Integrate accepted M17 planning without rewriting historical M11/M13-M16 artifacts."""
    _validate_zero_write_report(m11_report, contract=_M11_CONTRACT_REF, code="M18_M11")
    m11_items = _index_items(m11_report, "M18_M11")
    safe_items, private_items = _validate_m17_pair(m17_safe_report, m17_private_report)
    if set(m11_items) != set(safe_items):
        raise PostM17ReadinessError("M18_M11_M17_COHORT_DRIFT")

    reused_ids = {
        opportunity_id
        for opportunity_id, item in safe_items.items()
        if item.get("state") == "LIVE_UNCHANGED_REUSED"
    }
    _validate_guard(m17_guard_report, reused_ids)

    output: list[PostM17ReadinessItem] = []
    for opportunity_id in sorted(m11_items):
        safe_item = safe_items[opportunity_id]
        private_item = private_items[opportunity_id]
        state = safe_item.get("state")
        if state == "LIVE_UNCHANGED_REUSED":
            if safe_item.get("current_planning_ready") is not True:
                raise PostM17ReadinessError(
                    f"M18_REUSED_CURRENT_PLANNING_INVALID:{opportunity_id}"
                )
            output.append(_reused_item(opportunity_id, m11_items[opportunity_id], safe_item))
        elif state == "LIVE_CHANGED_REPLANNED":
            if safe_item.get("current_planning_ready") is not True:
                raise PostM17ReadinessError(
                    f"M18_REPLAN_CURRENT_PLANNING_INVALID:{opportunity_id}"
                )
            output.append(
                _replanned_item(
                    opportunity_id,
                    m11_items[opportunity_id],
                    private_item,
                    master,
                )
            )
        elif state == "LIVE_CHANGED_NOT_PLANNABLE":
            if safe_item.get("current_planning_ready") is not False:
                raise PostM17ReadinessError(
                    f"M18_NOT_PLANNABLE_STATE_INVALID:{opportunity_id}"
                )
            output.append(
                _not_plannable_item(
                    opportunity_id,
                    m11_items[opportunity_id],
                    private_item,
                )
            )
        else:
            raise PostM17ReadinessError(f"M18_M17_STATE_UNSUPPORTED:{opportunity_id}:{state}")
    return tuple(output)


__all__ = [
    "M18_POST_M17_READINESS_CONTRACT_REF",
    "PostM17ReadinessBlocker",
    "PostM17ReadinessError",
    "PostM17ReadinessItem",
    "build_post_m17_readiness_ledger",
]
