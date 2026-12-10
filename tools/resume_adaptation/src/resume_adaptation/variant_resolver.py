from __future__ import annotations

from .hashing import stable_hash
from .models import AdaptationSpec


def plan_signature(spec: AdaptationSpec) -> str:
    """Return a conservative content-reuse signature for a verified spec.

    The signature is channel-independent, but deliberately base-master-sensitive.
    Fact order is preserved because it is part of the rendered transformation,
    especially for REORDER/SELECT. Proposed text participates as well so a future
    paraphrase-capable stage cannot collapse semantically different bodies.
    """
    payload = {
        "master_revision_id": spec.master_revision_id,
        "master_content_hash": spec.master_content_hash,
        "decision": spec.decision.value,
        "operations": [
            {
                "type": operation.type.value,
                "section_id": operation.section_id,
                "fact_refs": list(operation.fact_refs),
                "proposed_text": operation.proposed_text,
            }
            for operation in spec.operations
        ],
    }
    return stable_hash(payload)
