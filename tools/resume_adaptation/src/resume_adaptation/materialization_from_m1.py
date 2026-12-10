from __future__ import annotations

from typing import Any, Sequence

from .hh_verification_adapter import HHVerificationEvidence, hh_vacancy_id_from_url
from .input_json import operations_from_json
from .materialization_dry_run import MaterializationDryRunCandidate
from .materialization_intent import HHFreshnessSnapshot, HumanGateSnapshot
from .models import AdaptationDecision, AdaptationSpec, ApplicationChannel, MasterSnapshot
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec


class M1MaterializationBridgeError(ValueError):
    """An accepted M1 result cannot be bridged to a zero-write M2 intent safely."""


def _required_text(mapping: dict[str, Any], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise M1MaterializationBridgeError(f"M1_BRIDGE_REQUIRED_TEXT_INVALID:{name}")
    return value.strip()


def _string_tuple(mapping: dict[str, Any], name: str) -> tuple[str, ...]:
    value = mapping.get(name, [])
    if not isinstance(value, list):
        raise M1MaterializationBridgeError(f"M1_BRIDGE_STRING_LIST_INVALID:{name}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_STRING_LIST_ITEM_INVALID:{name}"
            )
        output.append(item.strip())
    return tuple(output)


def spec_from_m1_report(data: object) -> AdaptationSpec:
    """Parse one accepted M1 spec payload without weakening its identity contract."""
    if not isinstance(data, dict):
        raise M1MaterializationBridgeError("M1_BRIDGE_SPEC_INVALID")
    operations_raw = data.get("operations")
    if not isinstance(operations_raw, list):
        raise M1MaterializationBridgeError("M1_BRIDGE_SPEC_OPERATIONS_INVALID")
    try:
        return AdaptationSpec(
            schema_version=1,
            spec_id=_required_text(data, "spec_id"),
            opportunity_id=_required_text(data, "opportunity_id"),
            vacancy_fingerprint=_required_text(data, "vacancy_fingerprint"),
            vacancy_source_url=_required_text(data, "vacancy_source_url"),
            vacancy_evidence_checked_at=_required_text(
                data, "vacancy_evidence_checked_at"
            ),
            application_channel=ApplicationChannel(
                _required_text(data, "application_channel")
            ),
            master_doc_id=_required_text(data, "master_doc_id"),
            master_revision_id=_required_text(data, "master_revision_id"),
            master_content_hash=_required_text(data, "master_content_hash"),
            decision=AdaptationDecision(_required_text(data, "decision")),
            operations=operations_from_json(operations_raw),
            vacancy_protected_terms=_string_tuple(data, "vacancy_protected_terms"),
            planner_runtime_version=_required_text(data, "planner_runtime_version"),
            spec_hash=_required_text(data, "spec_hash"),
        )
    except ValueError as exc:
        if isinstance(exc, M1MaterializationBridgeError):
            raise
        raise M1MaterializationBridgeError("M1_BRIDGE_SPEC_ENUM_OR_OPERATION_INVALID") from exc


def candidates_from_m1_report(
    report: dict[str, Any],
    *,
    master: MasterSnapshot,
    verification_evidence: Sequence[HHVerificationEvidence],
) -> tuple[MaterializationDryRunCandidate, ...]:
    if report.get("write_mode") != "READ_ONLY" or report.get("external_write_count") != 0:
        raise M1MaterializationBridgeError("M1_BRIDGE_REPORT_WRITE_BOUNDARY_INVALID")
    items = report.get("items")
    if not isinstance(items, list) or not items:
        raise M1MaterializationBridgeError("M1_BRIDGE_ITEMS_INVALID")

    by_vacancy = {item.vacancy_id: item for item in verification_evidence}
    if len(by_vacancy) != len(verification_evidence):
        raise M1MaterializationBridgeError("M1_BRIDGE_EVIDENCE_DUPLICATE_VACANCY")

    output: list[MaterializationDryRunCandidate] = []
    seen_opportunities: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise M1MaterializationBridgeError("M1_BRIDGE_ITEM_INVALID")
        opportunity_id = _required_text(item, "opportunity_id")
        if opportunity_id in seen_opportunities:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        seen_opportunities.add(opportunity_id)
        if item.get("state") != "PLANNED":
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_ITEM_NOT_PLANNED:{opportunity_id}"
            )

        spec = spec_from_m1_report(item.get("spec"))
        if spec.opportunity_id != opportunity_id:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_SPEC_OPPORTUNITY_MISMATCH:{opportunity_id}"
            )
        if spec.application_channel is not ApplicationChannel.HEADHUNTER:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_NON_HH_SPEC:{opportunity_id}"
            )
        try:
            assert_spec_identity(spec)
        except SpecIdentityError as exc:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_SPEC_IDENTITY_FAILED:{opportunity_id}:{exc}"
            ) from exc
        verification = verify_spec(spec, master)
        if not verification.passed:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_SPEC_VERIFICATION_FAILED:{opportunity_id}:"
                + ",".join(verification.errors)
            )
        recomputed_signature = plan_signature(spec)
        reported_signature = _required_text(item, "plan_signature")
        if reported_signature != recomputed_signature:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_PLAN_SIGNATURE_MISMATCH:{opportunity_id}"
            )

        vacancy_id = _required_text(item, "vacancy_id")
        evidence = by_vacancy.get(vacancy_id)
        if evidence is None:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_EVIDENCE_MISSING:{opportunity_id}:{vacancy_id}"
            )
        if hh_vacancy_id_from_url(spec.vacancy_source_url) != vacancy_id:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_SPEC_VACANCY_MISMATCH:{opportunity_id}:{vacancy_id}"
            )
        if evidence.exact_url != spec.vacancy_source_url:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_EVIDENCE_URL_MISMATCH:{opportunity_id}"
            )
        if evidence.evidence_digest != spec.vacancy_fingerprint:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_EVIDENCE_DIGEST_MISMATCH:{opportunity_id}"
            )
        if evidence.verified_at != spec.vacancy_evidence_checked_at:
            raise M1MaterializationBridgeError(
                f"M1_BRIDGE_EVIDENCE_TIMESTAMP_MISMATCH:{opportunity_id}"
            )

        output.append(
            MaterializationDryRunCandidate(
                spec=spec,
                plan_signature=recomputed_signature,
                expected_content_hash=None,
                freshness=HHFreshnessSnapshot(
                    vacancy_source_url=evidence.exact_url,
                    checked_at=evidence.verified_at or "",
                    vacancy_status=evidence.vacancy_status,
                    within_materialization_ttl=evidence.within_exact_ttl,
                    evidence_digest=evidence.evidence_digest or "",
                ),
                inventory=(),
                human_gates=HumanGateSnapshot(),
                variant_ref=None,
                patch_hash=None,
                coverage_review_required=any(
                    "CONTENT_COVERAGE_REVIEW" in reason
                    for reason in verification.review_reasons
                ),
                reusable_variant_requested=False,
            )
        )

    return tuple(sorted(output, key=lambda candidate: candidate.spec.opportunity_id))


__all__ = [
    "M1MaterializationBridgeError",
    "candidates_from_m1_report",
    "spec_from_m1_report",
]
