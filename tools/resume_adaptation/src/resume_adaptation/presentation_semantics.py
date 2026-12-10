from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .hashing import stable_hash
from .models import AdaptationSpec, ApplicationChannel, MasterSnapshot, OperationType
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

M10_PRESENTATION_CONTRACT_REF = "fact-presentation-semantics-v1"


class PresentationSemanticsError(ValueError):
    """An effective spec cannot be projected with accepted source semantics safely."""


@dataclass(frozen=True)
class PresentationProjectionAssessment:
    schema_version: int
    source_contract_ref: str
    opportunity_id: str
    spec_id: str
    spec_hash: str
    plan_signature: str
    projection_hash: str
    fact_count: int
    selected_fact_count: int
    emphasized_fact_count: int
    reordered_fact_count: int
    coverage_approval_bound: bool
    operation_type_counts: dict[str, int]
    expected_content_hash: None = None
    external_write_count: int = 0
    materialization_authority: bool = False


def _section_slots(master: MasterSnapshot) -> dict[str, list[int]]:
    slots: dict[str, list[int]] = {}
    for index, fact in enumerate(master.facts.values()):
        slots.setdefault(fact.section_id, []).append(index)
    return slots


def _apply_reorder(
    ordered_fact_ids: list[str],
    master: MasterSnapshot,
    section_id: str,
    fact_refs: tuple[str, ...],
) -> int:
    slots = _section_slots(master).get(section_id, [])
    if not slots:
        raise PresentationSemanticsError(f"M10_REORDER_SECTION_EMPTY:{section_id}")

    section_sequence = [ordered_fact_ids[index] for index in slots]
    current_positions: list[int] = []
    for fact_id in fact_refs:
        try:
            current_positions.append(section_sequence.index(fact_id))
        except ValueError as exc:
            raise PresentationSemanticsError(
                f"M10_REORDER_FACT_NOT_IN_SECTION:{section_id}:{fact_id}"
            ) from exc

    anchor = min(current_positions)
    referenced = set(fact_refs)
    remaining = [fact_id for fact_id in section_sequence if fact_id not in referenced]
    new_sequence = remaining[:anchor] + list(fact_refs) + remaining[anchor:]
    if len(new_sequence) != len(section_sequence) or set(new_sequence) != set(section_sequence):
        raise PresentationSemanticsError(f"M10_REORDER_SECTION_CARDINALITY_DRIFT:{section_id}")

    for slot, fact_id in zip(slots, new_sequence, strict=True):
        ordered_fact_ids[slot] = fact_id
    return len(fact_refs)


def assess_presentation_projection(
    spec: AdaptationSpec,
    master: MasterSnapshot,
    *,
    coverage_approval_bound: bool,
) -> PresentationProjectionAssessment:
    if spec.application_channel is not ApplicationChannel.HEADHUNTER:
        raise PresentationSemanticsError("M10_REQUIRES_HEADHUNTER_CHANNEL")
    try:
        assert_spec_identity(spec)
    except SpecIdentityError as exc:
        raise PresentationSemanticsError(f"M10_SPEC_IDENTITY_FAILED:{exc}") from exc

    verification = verify_spec(spec, master)
    if not verification.passed:
        raise PresentationSemanticsError(
            "M10_SPEC_VERIFICATION_FAILED:" + ",".join(verification.errors)
        )

    coverage_sensitive = any(
        operation.type in {OperationType.SELECT, OperationType.OMIT}
        for operation in spec.operations
    )
    if coverage_sensitive and not coverage_approval_bound:
        raise PresentationSemanticsError(
            f"M10_COVERAGE_APPROVAL_REQUIRED:{spec.opportunity_id}"
        )

    ordered_fact_ids = list(master.facts)
    selected_by: dict[str, list[str]] = {}
    emphasized_by: dict[str, list[str]] = {}
    reordered_facts: set[str] = set()
    reorder_participation: set[str] = set()

    for operation in spec.operations:
        if operation.type is OperationType.OMIT:
            raise PresentationSemanticsError(
                f"M10_OMIT_SEMANTICS_NOT_ACCEPTED:{spec.opportunity_id}:{operation.op_id}"
            )
        if operation.type is OperationType.PARAPHRASE_WITHIN_FACT:
            raise PresentationSemanticsError(
                f"M10_PARAPHRASE_SEMANTICS_NOT_ACCEPTED:{spec.opportunity_id}:{operation.op_id}"
            )

        if operation.type is OperationType.SELECT:
            for fact_id in operation.fact_refs:
                selected_by.setdefault(fact_id, []).append(operation.op_id)
            continue

        if operation.type is OperationType.EMPHASIZE:
            for fact_id in operation.fact_refs:
                emphasized_by.setdefault(fact_id, []).append(operation.op_id)
            continue

        if operation.type is OperationType.REORDER:
            overlap = reorder_participation.intersection(operation.fact_refs)
            if overlap:
                fact_id = sorted(overlap)[0]
                raise PresentationSemanticsError(
                    f"M10_REORDER_FACT_OVERLAP_UNRESOLVED:{spec.opportunity_id}:{fact_id}"
                )
            reorder_participation.update(operation.fact_refs)
            _apply_reorder(
                ordered_fact_ids,
                master,
                operation.section_id,
                operation.fact_refs,
            )
            reordered_facts.update(operation.fact_refs)
            continue

        raise PresentationSemanticsError(
            f"M10_OPERATION_TYPE_UNSUPPORTED:{spec.opportunity_id}:{operation.type.value}"
        )

    projected_facts: list[dict[str, object]] = []
    for fact_id in ordered_fact_ids:
        fact = master.fact(fact_id)
        if fact is None:
            raise PresentationSemanticsError(f"M10_MASTER_FACT_DISAPPEARED:{fact_id}")
        projected_facts.append(
            {
                "fact_id": fact_id,
                "section_id": fact.section_id,
                "text": fact.text,
                "source_revision": fact.source_revision,
                "selected_for_relevance": fact_id in selected_by,
                "selected_by": selected_by.get(fact_id, []),
                "emphasized": fact_id in emphasized_by,
                "emphasized_by": emphasized_by.get(fact_id, []),
            }
        )

    projection_hash = "sha256:" + stable_hash(
        {
            "schema_version": 1,
            "source_contract_ref": M10_PRESENTATION_CONTRACT_REF,
            "opportunity_id": spec.opportunity_id,
            "spec_id": spec.spec_id,
            "spec_hash": spec.spec_hash,
            "plan_signature": plan_signature(spec),
            "master_doc_id": master.master_doc_id,
            "master_revision_id": master.master_revision_id,
            "master_content_hash": master.master_content_hash,
            "facts": projected_facts,
        }
    )
    counts = Counter(operation.type.value for operation in spec.operations)
    return PresentationProjectionAssessment(
        schema_version=1,
        source_contract_ref=M10_PRESENTATION_CONTRACT_REF,
        opportunity_id=spec.opportunity_id,
        spec_id=spec.spec_id,
        spec_hash=spec.spec_hash,
        plan_signature=plan_signature(spec),
        projection_hash=projection_hash,
        fact_count=len(projected_facts),
        selected_fact_count=len(selected_by),
        emphasized_fact_count=len(emphasized_by),
        reordered_fact_count=len(reordered_facts),
        coverage_approval_bound=coverage_approval_bound,
        operation_type_counts=dict(sorted(counts.items())),
        expected_content_hash=None,
        external_write_count=0,
        materialization_authority=False,
    )


__all__ = [
    "M10_PRESENTATION_CONTRACT_REF",
    "PresentationProjectionAssessment",
    "PresentationSemanticsError",
    "assess_presentation_projection",
]
