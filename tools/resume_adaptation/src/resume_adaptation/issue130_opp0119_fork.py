from __future__ import annotations

from dataclasses import dataclass, replace

from .hashing import stable_hash
from .hh_strict_resume import (
    FullVisibleResume,
    FullVisibleVerification,
    full_visible_resume_hash,
    validate_adaptation_operations,
    verify_vacancy_fork,
)
from .issue130_master_projection import (
    MASTER_REVISION_ID,
    MASTER_V2_HASH,
    Issue130MasterProjection,
    load_issue130_master_projection,
)

OPPORTUNITY_ID = "OPP-0119"
VACANCY_ID = "137010109"
ADAPTATION_SPEC_ID = "RAS-OPP-0119-HH-STRICT-V1"


@dataclass(frozen=True, slots=True)
class OPP0119ForkPlan:
    opportunity_id: str
    vacancy_id: str
    exact_vacancy_title: str
    vacancy_ref: str
    master_revision: str
    master_hash: str
    adaptation_spec_id: str
    adaptation_spec_hash: str
    operations: tuple[dict[str, object], ...]
    master_fact_refs: tuple[str, ...]
    fork: FullVisibleResume
    verification: FullVisibleVerification


def build_opp0119_fork_plan(
    *,
    exact_current_vacancy_title: str,
    vacancy_ref: str,
) -> OPP0119ForkPlan:
    master: Issue130MasterProjection = load_issue130_master_projection()
    operations: tuple[dict[str, object], ...] = (
        {
            "operation": "SET_EXACT_TARGET_TITLE",
            "value": exact_current_vacancy_title,
            "vacancy_ref": vacancy_ref,
        },
    )
    known_fact_refs = set(master.snapshot.facts)
    validate_adaptation_operations(
        operations=operations,
        known_fact_refs=known_fact_refs,
        current_vacancy_title=exact_current_vacancy_title,
    )

    fork = replace(master.resume, target_title=exact_current_vacancy_title)
    verification = verify_vacancy_fork(
        master=master.resume,
        fork=fork,
        current_vacancy_title=exact_current_vacancy_title,
    )
    if not verification.passed:
        raise ValueError("OPP0119_FORK_PLAN_NOT_MASTER_TRACEABLE")

    master_fact_refs = tuple(
        sorted(
            {
                ref
                for refs in master.fact_refs_by_field.values()
                for ref in refs
            }
        )
    )
    spec_core = {
        "schema_version": 1,
        "opportunity_id": OPPORTUNITY_ID,
        "vacancy_id": VACANCY_ID,
        "exact_vacancy_title": exact_current_vacancy_title,
        "vacancy_ref": vacancy_ref,
        "master_revision": MASTER_REVISION_ID,
        "master_hash": MASTER_V2_HASH,
        "adaptation_spec_id": ADAPTATION_SPEC_ID,
        "operations": list(operations),
        "master_fact_refs": list(master_fact_refs),
        "fork_full_visible_hash": full_visible_resume_hash(fork),
    }
    return OPP0119ForkPlan(
        opportunity_id=OPPORTUNITY_ID,
        vacancy_id=VACANCY_ID,
        exact_vacancy_title=exact_current_vacancy_title,
        vacancy_ref=vacancy_ref,
        master_revision=MASTER_REVISION_ID,
        master_hash=MASTER_V2_HASH,
        adaptation_spec_id=ADAPTATION_SPEC_ID,
        adaptation_spec_hash="sha256:" + stable_hash(spec_core),
        operations=operations,
        master_fact_refs=master_fact_refs,
        fork=fork,
        verification=verification,
    )


__all__ = [
    "ADAPTATION_SPEC_ID",
    "OPPORTUNITY_ID",
    "OPP0119ForkPlan",
    "VACANCY_ID",
    "build_opp0119_fork_plan",
]
