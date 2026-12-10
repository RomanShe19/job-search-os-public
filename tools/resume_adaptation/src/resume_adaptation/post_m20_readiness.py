from __future__ import annotations

from collections import Counter
from typing import Any, Mapping

from .input_json import operations_from_json
from .models import AdaptationDecision, AdaptationSpec, ApplicationChannel, MasterSnapshot
from .presentation_semantics import PresentationSemanticsError, assess_presentation_projection
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

M21_POST_M20_READINESS_CONTRACT_REF = "post-m20-current-readiness-v1"
_M18_CONTRACT_REF = "post-m17-current-readiness-v1"
_M17_CONTRACT_REF = "current-hh-plan-reconciliation-v1"
_M19_CONTRACT_REF = "current-coverage-review-packet-v1"
_M20_CONTRACT_REF = "current-coverage-review-decision-v1"
_COVERAGE_BLOCKER = "CURRENT_COVERAGE_REVIEW_REQUIRED"


class PostM20ReadinessError(ValueError):
    """Accepted M20 exact-plan coverage decisions cannot be integrated safely."""


def _required_text(mapping: Mapping[str, Any], name: str, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise PostM20ReadinessError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise PostM20ReadinessError(f"{code}:{name}")
    return value


def _text_list(mapping: Mapping[str, Any], name: str, code: str) -> tuple[str, ...]:
    value = mapping.get(name)
    if not isinstance(value, list):
        raise PostM20ReadinessError(f"{code}:{name}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PostM20ReadinessError(f"{code}:{name}")
        output.append(item.strip())
    if len(output) != len(set(output)):
        raise PostM20ReadinessError(f"{code}_DUPLICATE:{name}")
    return tuple(output)


def _index_items(report: Mapping[str, Any], code: str) -> dict[str, Mapping[str, Any]]:
    raw_items = report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise PostM20ReadinessError(f"{code}_ITEMS_INVALID")
    output: dict[str, Mapping[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            raise PostM20ReadinessError(f"{code}_ITEM_INVALID")
        opportunity_id = _required_text(raw, "opportunity_id", f"{code}_IDENTITY_INVALID")
        if opportunity_id in output:
            raise PostM20ReadinessError(f"{code}_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        output[opportunity_id] = raw
    return output


def _assert_zero_write(
    report: Mapping[str, Any], *, contract_ref: str, code: str, human_authority: bool | None = None
) -> None:
    expected = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": contract_ref,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    for name, expected_value in expected.items():
        if report.get(name) != expected_value:
            raise PostM20ReadinessError(f"{code}_{name.upper()}_INVALID")
    if human_authority is not None and report.get("human_approval_authority") is not human_authority:
        raise PostM20ReadinessError(f"{code}_HUMAN_APPROVAL_AUTHORITY_INVALID")


def _spec_from_mapping(raw: Mapping[str, Any]) -> AdaptationSpec:
    operations_raw = raw.get("operations")
    if not isinstance(operations_raw, list):
        raise PostM20ReadinessError("M21_REPLACEMENT_SPEC_OPERATIONS_INVALID")
    try:
        spec = AdaptationSpec(
            schema_version=_required_int(raw, "schema_version", "M21_REPLACEMENT_SPEC_INVALID"),
            spec_id=_required_text(raw, "spec_id", "M21_REPLACEMENT_SPEC_INVALID"),
            opportunity_id=_required_text(
                raw, "opportunity_id", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            vacancy_fingerprint=_required_text(
                raw, "vacancy_fingerprint", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            vacancy_source_url=_required_text(
                raw, "vacancy_source_url", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            vacancy_evidence_checked_at=_required_text(
                raw, "vacancy_evidence_checked_at", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            application_channel=ApplicationChannel(
                _required_text(raw, "application_channel", "M21_REPLACEMENT_SPEC_INVALID")
            ),
            master_doc_id=_required_text(
                raw, "master_doc_id", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            master_revision_id=_required_text(
                raw, "master_revision_id", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            master_content_hash=_required_text(
                raw, "master_content_hash", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            decision=AdaptationDecision(
                _required_text(raw, "decision", "M21_REPLACEMENT_SPEC_INVALID")
            ),
            operations=operations_from_json(operations_raw),
            vacancy_protected_terms=_text_list(
                raw,
                "vacancy_protected_terms",
                "M21_REPLACEMENT_SPEC_PROTECTED_TERMS_INVALID",
            ),
            planner_runtime_version=_required_text(
                raw, "planner_runtime_version", "M21_REPLACEMENT_SPEC_INVALID"
            ),
            spec_hash=_required_text(raw, "spec_hash", "M21_REPLACEMENT_SPEC_INVALID"),
        )
    except (TypeError, ValueError) as exc:
        raise PostM20ReadinessError("M21_REPLACEMENT_SPEC_INVALID") from exc
    try:
        assert_spec_identity(spec)
    except SpecIdentityError as exc:
        raise PostM20ReadinessError(f"M21_REPLACEMENT_SPEC_IDENTITY_FAILED:{exc}") from exc
    return spec


def _validate_sources(
    m18_report: Mapping[str, Any],
    m17_private_report: Mapping[str, Any],
    m19_safe_report: Mapping[str, Any],
    m20_decisions: Mapping[str, Any],
    *,
    actual_m19_safe_sha256: str,
) -> tuple[
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
]:
    _assert_zero_write(m18_report, contract_ref=_M18_CONTRACT_REF, code="M21_M18")
    _assert_zero_write(m17_private_report, contract_ref=_M17_CONTRACT_REF, code="M21_M17")
    _assert_zero_write(
        m19_safe_report,
        contract_ref=_M19_CONTRACT_REF,
        code="M21_M19",
        human_authority=False,
    )
    _assert_zero_write(m20_decisions, contract_ref=_M20_CONTRACT_REF, code="M21_M20")

    if m20_decisions.get("coverage_review_decision_authority") is not True:
        raise PostM20ReadinessError("M21_M20_DECISION_AUTHORITY_INVALID")
    if m20_decisions.get("decision_authority_scope") != "EXACT_BOUND_PLAN_IDENTITIES_ONLY":
        raise PostM20ReadinessError("M21_M20_DECISION_SCOPE_INVALID")
    if m20_decisions.get("all_cases_decided") is not True:
        raise PostM20ReadinessError("M21_M20_DECISIONS_INCOMPLETE")
    if m20_decisions.get("source_m19_safe_report_sha256") != actual_m19_safe_sha256:
        raise PostM20ReadinessError("M21_M20_M19_SAFE_HASH_DRIFT")
    if m20_decisions.get("source_m19_private_packet_sha256") != m19_safe_report.get(
        "private_packet_sha256"
    ):
        raise PostM20ReadinessError("M21_M20_M19_PRIVATE_HASH_DRIFT")

    m18_items = _index_items(m18_report, "M21_M18")
    m17_items = _index_items(m17_private_report, "M21_M17")
    m19_items = _index_items(m19_safe_report, "M21_M19")
    m20_items = _index_items(m20_decisions, "M21_M20")

    if set(m18_items) != set(m17_items):
        raise PostM20ReadinessError("M21_M18_M17_COHORT_DRIFT")

    review_ids = {
        opportunity_id
        for opportunity_id, item in m18_items.items()
        if item.get("current_coverage_gate_state") == "REVIEW_REQUIRED"
    }
    if review_ids != set(m19_items) or review_ids != set(m20_items):
        raise PostM20ReadinessError("M21_REVIEW_COHORT_DRIFT")
    if len(review_ids) != 3:
        raise PostM20ReadinessError(f"M21_REVIEW_COHORT_COUNT_INVALID:{len(review_ids)}")
    if m18_report.get("current_coverage_review_required_count") != len(review_ids):
        raise PostM20ReadinessError("M21_M18_REVIEW_COUNT_DRIFT")
    if m19_safe_report.get("review_case_count") != len(review_ids):
        raise PostM20ReadinessError("M21_M19_REVIEW_COUNT_DRIFT")
    if m20_decisions.get("decision_count") != len(review_ids):
        raise PostM20ReadinessError("M21_M20_DECISION_COUNT_DRIFT")
    if m20_decisions.get("approved_coverage_count") != len(review_ids):
        raise PostM20ReadinessError("M21_M20_APPROVAL_COUNT_DRIFT")
    if m20_decisions.get("rejected_plan_count") != 0 or m20_decisions.get(
        "request_replan_count"
    ) != 0:
        raise PostM20ReadinessError("M21_M20_NON_APPROVAL_DECISION_PRESENT")

    return m18_items, m17_items, m19_items, m20_items


def build_post_m20_readiness_report(
    m18_report: Mapping[str, Any],
    m17_private_report: Mapping[str, Any],
    m19_safe_report: Mapping[str, Any],
    m20_decisions: Mapping[str, Any],
    *,
    master: MasterSnapshot,
    actual_m19_safe_sha256: str,
) -> dict[str, object]:
    """Clear only exact approved current coverage gates and recompute their source projections."""
    m18_items, m17_items, m19_items, m20_items = _validate_sources(
        m18_report,
        m17_private_report,
        m19_safe_report,
        m20_decisions,
        actual_m19_safe_sha256=actual_m19_safe_sha256,
    )

    output_items: list[dict[str, object]] = []
    recomputed_projection_count = 0
    blocker_counts: Counter[str] = Counter()

    for opportunity_id in sorted(m18_items):
        source = dict(m18_items[opportunity_id])
        if opportunity_id in m20_items:
            decision = m20_items[opportunity_id]
            m19_item = m19_items[opportunity_id]
            m17_item = m17_items[opportunity_id]

            identity = (
                source.get("current_effective_spec_id"),
                source.get("current_effective_spec_hash"),
                source.get("current_effective_plan_signature"),
            )
            expected_identity = (
                decision.get("spec_id"),
                decision.get("spec_hash"),
                decision.get("plan_signature"),
            )
            m19_identity = (
                m19_item.get("spec_id"),
                m19_item.get("spec_hash"),
                m19_item.get("plan_signature"),
            )
            if identity != expected_identity or identity != m19_identity:
                raise PostM20ReadinessError(
                    f"M21_EXACT_PLAN_IDENTITY_DRIFT:{opportunity_id}"
                )
            if decision.get("decision") != "APPROVE_COVERAGE" or decision.get(
                "coverage_review_approved"
            ) is not True:
                raise PostM20ReadinessError(f"M21_APPROVAL_MISSING:{opportunity_id}")
            if m19_item.get("review_state") != "PENDING_HUMAN_REVIEW":
                raise PostM20ReadinessError(f"M21_M19_CASE_NOT_PENDING:{opportunity_id}")

            replacement_raw = m17_item.get("replacement_spec")
            if not isinstance(replacement_raw, Mapping):
                raise PostM20ReadinessError(f"M21_REPLACEMENT_SPEC_MISSING:{opportunity_id}")
            spec = _spec_from_mapping(replacement_raw)
            if spec.opportunity_id != opportunity_id:
                raise PostM20ReadinessError(
                    f"M21_REPLACEMENT_OPPORTUNITY_DRIFT:{opportunity_id}"
                )
            if (spec.spec_id, spec.spec_hash, plan_signature(spec)) != identity:
                raise PostM20ReadinessError(
                    f"M21_REPLACEMENT_PLAN_IDENTITY_DRIFT:{opportunity_id}"
                )
            verification = verify_spec(spec, master)
            if not verification.passed:
                raise PostM20ReadinessError(
                    f"M21_REPLACEMENT_VERIFICATION_FAILED:{opportunity_id}"
                )
            try:
                projection = assess_presentation_projection(
                    spec,
                    master,
                    coverage_approval_bound=True,
                )
            except PresentationSemanticsError as exc:
                raise PostM20ReadinessError(
                    f"M21_PROJECTION_FAILED:{opportunity_id}:{exc}"
                ) from exc

            blockers = list(_text_list(source, "blockers", "M21_M18_BLOCKERS_INVALID"))
            if _COVERAGE_BLOCKER not in blockers:
                raise PostM20ReadinessError(
                    f"M21_M18_COVERAGE_BLOCKER_MISSING:{opportunity_id}"
                )
            blockers = [blocker for blocker in blockers if blocker != _COVERAGE_BLOCKER]
            source["current_coverage_gate_state"] = "SATISFIED_BY_M20_EXPLICIT_APPROVAL"
            source["current_source_projection_state"] = "RECOMPUTED_AFTER_M20_APPROVAL"
            source["current_source_projection_hash"] = projection.projection_hash
            source["blockers"] = blockers
            source["m20_coverage_decision"] = "APPROVE_COVERAGE"
            source["m20_coverage_decision_bound"] = True
            recomputed_projection_count += 1
        else:
            source["m20_coverage_decision"] = None
            source["m20_coverage_decision_bound"] = False

        blockers = _text_list(source, "blockers", "M21_OUTPUT_BLOCKERS_INVALID")
        blocker_counts.update(blockers)
        source["external_write_count"] = 0
        source["pipeline_write_count"] = 0
        source["hh_mutation_count"] = 0
        source["materialization_authority"] = False
        source["mutation_authority"] = False
        output_items.append(source)

    candidate_count = len(output_items)
    planning_ready = sum(item.get("current_effective_spec_id") is not None for item in output_items)
    not_plannable = sum(
        item.get("current_planning_state") == "BLOCKED_NOT_PLANNABLE" for item in output_items
    )
    coverage_required = sum(
        _COVERAGE_BLOCKER in item.get("blockers", []) for item in output_items
    )
    projection_ready = sum(
        item.get("current_source_projection_hash") is not None for item in output_items
    )
    ready_for_authorization = sum(not item.get("blockers") for item in output_items)

    if candidate_count != 39:
        raise PostM20ReadinessError(f"M21_CANDIDATE_COUNT_INVALID:{candidate_count}")
    if planning_ready != 38 or not_plannable != 1:
        raise PostM20ReadinessError(
            f"M21_PLANNING_ACCOUNTING_INVALID:{planning_ready}:{not_plannable}"
        )
    if coverage_required != 0:
        raise PostM20ReadinessError(f"M21_COVERAGE_BLOCKERS_REMAIN:{coverage_required}")
    if recomputed_projection_count != 3 or projection_ready != 38:
        raise PostM20ReadinessError(
            f"M21_PROJECTION_ACCOUNTING_INVALID:{recomputed_projection_count}:{projection_ready}"
        )
    if ready_for_authorization != 0:
        raise PostM20ReadinessError(
            f"M21_PREMATURE_AUTHORIZATION_READY:{ready_for_authorization}"
        )

    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M21_POST_M20_READINESS_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "candidate_count": candidate_count,
        "current_planning_ready_count": planning_ready,
        "current_not_plannable_count": not_plannable,
        "current_coverage_review_required_count": coverage_required,
        "m20_approved_coverage_count": 3,
        "current_source_projection_ready_count": projection_ready,
        "recomputed_after_m20_approval_count": recomputed_projection_count,
        "ready_for_explicit_authorization_count": ready_for_authorization,
        "blocker_counts": dict(sorted(blocker_counts.items())),
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": output_items,
    }


__all__ = [
    "M21_POST_M20_READINESS_CONTRACT_REF",
    "PostM20ReadinessError",
    "build_post_m20_readiness_report",
]
