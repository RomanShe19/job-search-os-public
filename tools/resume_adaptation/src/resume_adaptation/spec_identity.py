from __future__ import annotations

from .hashing import stable_hash
from .models import AdaptationSpec, dataclass_to_dict


class SpecIdentityError(ValueError):
    """An AdaptationSpec immutable identity does not match its semantic payload."""


def expected_spec_hash(spec: AdaptationSpec) -> str:
    semantic_core = {
        "schema_version": spec.schema_version,
        "opportunity_id": spec.opportunity_id,
        "vacancy_fingerprint": spec.vacancy_fingerprint,
        "master_doc_id": spec.master_doc_id,
        "master_revision_id": spec.master_revision_id,
        "master_content_hash": spec.master_content_hash,
        "decision": spec.decision.value,
        "operations": dataclass_to_dict(spec.operations),
        "vacancy_protected_terms": list(spec.vacancy_protected_terms),
        "planner_runtime_version": spec.planner_runtime_version,
    }
    return stable_hash(semantic_core)


def assert_spec_identity(spec: AdaptationSpec) -> None:
    if spec.schema_version != 1:
        raise SpecIdentityError("SPEC_IDENTITY_SCHEMA_VERSION_INVALID")
    digest = expected_spec_hash(spec)
    if spec.spec_hash != digest:
        raise SpecIdentityError(f"SPEC_IDENTITY_HASH_MISMATCH:{spec.opportunity_id}")
    expected_spec_id = f"RAS-{spec.opportunity_id}-{digest[:12]}"
    if spec.spec_id != expected_spec_id:
        raise SpecIdentityError(f"SPEC_IDENTITY_ID_MISMATCH:{spec.opportunity_id}")


__all__ = ["SpecIdentityError", "assert_spec_identity", "expected_spec_hash"]
