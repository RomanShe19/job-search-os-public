from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .hashing import stable_hash
from .models import AdaptationSpec, ApplicationChannel, MasterSnapshot, OperationType
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

HH_RENDER_CONTRACT_REF = "hh-native-render-contract-v1"


class HHRenderContractError(ValueError):
    """A verified adaptation spec cannot be bound to the render contract safely."""


class HHRenderContractBlocker(StrEnum):
    HH_NATIVE_FIELD_MAPPING_UNRESOLVED = "HH_NATIVE_FIELD_MAPPING_UNRESOLVED"
    SELECT_SCOPE_UNRESOLVED = "SELECT_SCOPE_UNRESOLVED"
    REORDER_PLACEMENT_UNRESOLVED = "REORDER_PLACEMENT_UNRESOLVED"
    EMPHASIS_PRESENTATION_UNRESOLVED = "EMPHASIS_PRESENTATION_UNRESOLVED"
    PARAPHRASE_MULTI_FACT_SCOPE_UNRESOLVED = "PARAPHRASE_MULTI_FACT_SCOPE_UNRESOLVED"
    CONTENT_OPERATION_COMPOSITION_UNRESOLVED = "CONTENT_OPERATION_COMPOSITION_UNRESOLVED"


@dataclass(frozen=True)
class HHRenderContractAssessment:
    schema_version: int
    source_contract_ref: str
    opportunity_id: str
    spec_id: str
    render_input_hash: str
    canonical_projection_hash: str | None
    expected_content_hash: str | None
    blockers: tuple[HHRenderContractBlocker, ...]
    external_write_count: int = 0
    materialization_authority: bool = False

    @property
    def canonical_projection_resolved(self) -> bool:
        return self.canonical_projection_hash is not None

    @property
    def channel_content_identity_ready(self) -> bool:
        return self.expected_content_hash is not None and not self.blockers


def _render_input_hash(spec: AdaptationSpec, master: MasterSnapshot) -> str:
    return "sha256:" + stable_hash(
        {
            "schema_version": 1,
            "source_contract_ref": HH_RENDER_CONTRACT_REF,
            "channel": spec.application_channel.value,
            "spec_id": spec.spec_id,
            "spec_hash": spec.spec_hash,
            "plan_signature": plan_signature(spec),
            "master_doc_id": master.master_doc_id,
            "master_revision_id": master.master_revision_id,
            "master_content_hash": master.master_content_hash,
            # MasterSnapshot preserves accepted paragraph order through mapping insertion order.
            # Bind that order explicitly instead of relying on implicit dict serialization.
            "master_fact_order": list(master.facts),
        }
    )


def _projection_hash(
    spec: AdaptationSpec,
    master: MasterSnapshot,
) -> tuple[str | None, tuple[HHRenderContractBlocker, ...]]:
    blockers: list[HHRenderContractBlocker] = []
    ordered_fact_ids = list(master.facts)
    replacement_text: dict[str, str] = {}
    content_mutations: dict[str, int] = {}

    for operation in spec.operations:
        if operation.type is OperationType.SELECT:
            blockers.append(HHRenderContractBlocker.SELECT_SCOPE_UNRESOLVED)
            continue
        if operation.type is OperationType.REORDER:
            blockers.append(HHRenderContractBlocker.REORDER_PLACEMENT_UNRESOLVED)
            continue
        if operation.type is OperationType.EMPHASIZE:
            blockers.append(HHRenderContractBlocker.EMPHASIS_PRESENTATION_UNRESOLVED)
            continue

        if operation.type in {OperationType.OMIT, OperationType.PARAPHRASE_WITHIN_FACT}:
            for fact_id in operation.fact_refs:
                content_mutations[fact_id] = content_mutations.get(fact_id, 0) + 1

        if operation.type is OperationType.OMIT:
            omitted = set(operation.fact_refs)
            ordered_fact_ids = [fact_id for fact_id in ordered_fact_ids if fact_id not in omitted]
            continue

        if operation.type is OperationType.PARAPHRASE_WITHIN_FACT:
            if len(operation.fact_refs) != 1:
                blockers.append(
                    HHRenderContractBlocker.PARAPHRASE_MULTI_FACT_SCOPE_UNRESOLVED
                )
                continue
            replacement_text[operation.fact_refs[0]] = operation.proposed_text or ""

    if any(count > 1 for count in content_mutations.values()):
        blockers.append(HHRenderContractBlocker.CONTENT_OPERATION_COMPOSITION_UNRESOLVED)

    blockers = list(dict.fromkeys(blockers))
    semantic_blockers = tuple(blockers)
    if semantic_blockers:
        return None, semantic_blockers

    projected = []
    for fact_id in ordered_fact_ids:
        fact = master.fact(fact_id)
        if fact is None:
            raise HHRenderContractError(f"RENDER_MASTER_FACT_DISAPPEARED:{fact_id}")
        projected.append(
            {
                "fact_id": fact_id,
                "section_id": fact.section_id,
                "text": replacement_text.get(fact_id, fact.text),
                "source_revision": fact.source_revision,
            }
        )
    return (
        "sha256:"
        + stable_hash(
            {
                "schema_version": 1,
                "projection_contract": "fact-sequence-v1",
                "facts": projected,
            }
        ),
        (),
    )


def assess_hh_render_contract(
    spec: AdaptationSpec,
    master: MasterSnapshot,
) -> HHRenderContractAssessment:
    """Build a deterministic zero-write render-input identity and fail closed on ambiguity.

    This contract deliberately does not infer an HH-native field/template mapping. A canonical
    factual projection can be computed for transformations whose text/selection semantics are
    exact, but it is not promoted to an HH artifact content hash until a separate accepted
    native-field mapping and authenticated read-back contract exist.
    """
    if spec.application_channel is not ApplicationChannel.HEADHUNTER:
        raise HHRenderContractError("HH_RENDER_CONTRACT_REQUIRES_HEADHUNTER_CHANNEL")
    try:
        assert_spec_identity(spec)
    except SpecIdentityError as exc:
        raise HHRenderContractError(f"HH_RENDER_SPEC_IDENTITY_FAILED:{exc}") from exc
    verification = verify_spec(spec, master)
    if not verification.passed:
        raise HHRenderContractError(
            "HH_RENDER_SPEC_VERIFICATION_FAILED:" + ",".join(verification.errors)
        )

    projection_hash, semantic_blockers = _projection_hash(spec, master)
    blockers = tuple(
        dict.fromkeys(
            (
                *semantic_blockers,
                HHRenderContractBlocker.HH_NATIVE_FIELD_MAPPING_UNRESOLVED,
            )
        )
    )
    return HHRenderContractAssessment(
        schema_version=1,
        source_contract_ref=HH_RENDER_CONTRACT_REF,
        opportunity_id=spec.opportunity_id,
        spec_id=spec.spec_id,
        render_input_hash=_render_input_hash(spec, master),
        canonical_projection_hash=projection_hash,
        expected_content_hash=None,
        blockers=blockers,
        external_write_count=0,
        materialization_authority=False,
    )


__all__ = [
    "HH_RENDER_CONTRACT_REF",
    "HHRenderContractAssessment",
    "HHRenderContractBlocker",
    "HHRenderContractError",
    "assess_hh_render_contract",
]
