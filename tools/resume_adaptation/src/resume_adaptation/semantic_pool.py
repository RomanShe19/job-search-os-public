"""#137 deterministic semantic HH resume-family routing and immutable slot guards.

No authority to edit or delete HH resumes, change shared HH profile, or
submit applications. HH/Google Sheets are authoritative; this is proof only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Mapping

from .cover_editorial_gate import verify_editorial_review
from .cover_format_gate import validate_cover_format

_HEX = re.compile(r"^sha256:[0-9a-f]{64}$")
_OPP = re.compile(r"^OPP-[0-9]{4,}$")
_HH_ID = re.compile(r"^[a-f0-9]{16,64}$")
_KNOWN_STATES = frozenset({"FROZEN_ACTIVE", "LEGACY_SENT", "CANONICAL_BASE",
                           "UNKNOWN_HOLD", "FREE_VERIFIED", "RESERVED_PRE_SEND"})


class PoolBlock(ValueError):
    """Candidate-local inability to establish truthful semantic fit."""


class PoolStop(RuntimeError):
    """Systemic identity, immutable-content or lifecycle conflict."""


class SlotState(StrEnum):
    UNKNOWN_HOLD = "UNKNOWN_HOLD"
    FREE_VERIFIED = "FREE_VERIFIED"
    RESERVED_PRE_SEND = "RESERVED_PRE_SEND"
    FROZEN_ACTIVE = "FROZEN_ACTIVE"
    CANONICAL_BASE = "CANONICAL_BASE"
    LEGACY_SENT = "LEGACY_SENT"


@dataclass(frozen=True, slots=True)
class SlotProof:
    hh_resume_id: str
    title: str
    state: SlotState
    full_visible_sha256: str
    master_sha256: str
    history_scope: str
    first_used_opp: str | None = None
    observed_at: str = ""
    full_visible_verified: bool = False

    def validate(self) -> None:
        if not _HH_ID.fullmatch(self.hh_resume_id) or not self.title.strip():
            raise PoolStop("HH_SLOT_ID_OR_TITLE_INVALID")
        if not _HEX.fullmatch(self.full_visible_sha256) or not _HEX.fullmatch(self.master_sha256):
            raise PoolStop("HH_SLOT_OR_MASTER_HASH_INVALID")
        if self.state.value not in _KNOWN_STATES:
            raise PoolStop("HH_SLOT_STATE_INVALID")
        if self.state == SlotState.FROZEN_ACTIVE and not self.first_used_opp:
            raise PoolStop("FROZEN_SLOT_FIRST_USE_EVIDENCE_MISSING")
        if self.state == SlotState.RESERVED_PRE_SEND:
            # A freshly completed, never-sent profile is available for
            # preparation. It is NOT FROZEN_ACTIVE until an actual send.
            if self.first_used_opp is not None or self.history_scope not in {
                "HH_AND_SHEETS_CONFIRMED_NO_USE",
                "USER_ALL_TIME_ATTESTED_CURRENT_12_DRAFT_IDS",
            }:
                raise PoolStop("PRE_SEND_SLOT_NO_SUBMISSION_PROOF_REQUIRED")
        if (self.state == SlotState.FREE_VERIFIED
            and self.history_scope not in {
                "HH_AND_SHEETS_CONFIRMED_NO_USE",
                "USER_ALL_TIME_ATTESTED_CURRENT_12_DRAFT_IDS",
            }):
            raise PoolStop("UNPUBLISHED_NOT_PROOF_OF_FREE_SLOT")


@dataclass(frozen=True, slots=True)
class ResumeFamily:
    family_id: str
    version: int
    professional_title: str
    slot: SlotProof
    core_requirements: frozenset[str]
    fact_refs: frozenset[str]
    excluded_requirements: frozenset[str] = frozenset()

    def validate(self, master_facts: frozenset[str], master_sha256: str) -> None:
        self.slot.validate()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{2,60}", self.family_id) or self.version < 1:
            raise PoolStop("FAMILY_ID_VERSION_INVALID")
        if not self.professional_title.strip() or self.professional_title != self.slot.title:
            raise PoolStop("FAMILY_TITLE_SLOT_DRIFT")
        if self.slot.master_sha256 != master_sha256 or not self.slot.full_visible_verified:
            raise PoolStop("FAMILY_MASTER_OR_FULL_VISIBLE_UNVERIFIED")
        if not self.fact_refs or not self.fact_refs <= master_facts:
            raise PoolStop("FAMILY_FACTREF_UNSUPPORTED")
        if not self.core_requirements or self.core_requirements & self.excluded_requirements:
            raise PoolStop("FAMILY_CAPABILITY_CONFLICT")
        if self.slot.state not in {SlotState.FROZEN_ACTIVE, SlotState.RESERVED_PRE_SEND}:
            raise PoolBlock("FAMILY_NOT_MATERIALIZED_OR_HOLD")


@dataclass(frozen=True, slots=True)
class QualifiedJD:
    opportunity_id: str
    vacancy_id: str
    current_title: str
    core_requirements: frozenset[str]
    evidence_refs: Mapping[str, tuple[str, ...]]
    unsupported_central: frozenset[str] = frozenset()
    # Separately attested applicant availability is not a master career fact.
    user_owned_requirements: frozenset[str] = frozenset()
    user_owned_confirmed: frozenset[str] = frozenset()
    desirable_requirements: frozenset[str] = frozenset()
    qualification_reviewed: bool = False
    source_status: str = "UNVERIFIED"
    observed_at: str = ""

    def validate(self, master_facts: frozenset[str]) -> None:
        if not _OPP.fullmatch(self.opportunity_id) or not re.fullmatch(r"[1-9][0-9]{5,15}", self.vacancy_id):
            raise PoolStop("JD_OPP_OR_VACANCY_ID_INVALID")
        if self.source_status != "LIVE" or not self.current_title.strip() or not self.observed_at:
            raise PoolBlock("CURRENT_LIVE_JD_NOT_VERIFIED")
        if not self.qualification_reviewed:
            raise PoolBlock("JD_MUST_HAVE_DESIRABLE_REVIEW_MISSING")
        if not self.core_requirements:
            raise PoolBlock("JD_CORE_REQUIREMENTS_MISSING")
        if (self.core_requirements & self.desirable_requirements
            or self.user_owned_requirements & self.desirable_requirements
            or self.user_owned_requirements & self.core_requirements):
            raise PoolBlock("JD_REQUIREMENT_CLASSIFICATION_CONFLICT")
        if not self.user_owned_confirmed <= self.user_owned_requirements:
            raise PoolBlock("JD_USER_CONFIRMATION_OUTSIDE_SCOPE")
        if self.user_owned_requirements - self.user_owned_confirmed:
            raise PoolBlock("USER_OWNED_MECHANIC_UNCONFIRMED")
        for requirement, refs in self.evidence_refs.items():
            if requirement not in self.core_requirements or not refs or any(ref not in master_facts for ref in refs):
                raise PoolBlock("JD_EVIDENCE_REF_UNSUPPORTED")


@dataclass(frozen=True, slots=True)
class FamilyAssignment:
    opportunity_id: str
    vacancy_id: str
    family_id: str
    family_version: int
    hh_resume_id: str
    full_visible_sha256: str
    matched_requirements: tuple[str, ...]
    fact_refs: tuple[str, ...]


def route_family(
    jd: QualifiedJD, families: tuple[ResumeFamily, ...], *,
    master_facts: frozenset[str], master_sha256: str,
) -> FamilyAssignment:
    jd.validate(master_facts)
    if jd.unsupported_central:
        raise PoolBlock("FAMILY_NOT_SUPPORTED:CENTRAL_MUST_HAVE")
    if len({family.family_id for family in families}) != len(families):
        raise PoolStop("DUPLICATE_FAMILY_ID")
    valid: list[ResumeFamily] = []
    for family in families:
        try:
            family.validate(master_facts, master_sha256)
        except PoolBlock:
            continue
        if jd.core_requirements & family.excluded_requirements:
            continue
        if not jd.core_requirements <= family.core_requirements:
            continue
        if not all(jd.evidence_refs.get(req) for req in jd.core_requirements):
            continue
        if not all(set(jd.evidence_refs[req]) & family.fact_refs for req in jd.core_requirements):
            continue
        valid.append(family)
    if not valid:
        raise PoolBlock("FAMILY_NOT_SUPPORTED")
    # Narrowest family is selected; tied distinct IDs are ambiguous and stop locally.
    valid.sort(key=lambda f: (len(f.core_requirements - jd.core_requirements), f.family_id))
    best = valid[0]
    if len(valid) > 1 and len(valid[1].core_requirements - jd.core_requirements) == len(best.core_requirements - jd.core_requirements):
        raise PoolBlock("FAMILY_AMBIGUOUS_TOP1")
    return FamilyAssignment(
        opportunity_id=jd.opportunity_id, vacancy_id=jd.vacancy_id,
        family_id=best.family_id, family_version=best.version,
        hh_resume_id=best.slot.hh_resume_id,
        full_visible_sha256=best.slot.full_visible_sha256,
        matched_requirements=tuple(sorted(jd.core_requirements)),
        fact_refs=tuple(sorted(set().union(*(jd.evidence_refs[r] for r in jd.core_requirements)))),
    )


def guard_exact_immutable_readback(
    *, assignment: FamilyAssignment, slot: SlotProof, actual_hh_resume_id: str,
    actual_title: str, actual_full_visible_sha256: str, master_sha256: str,
    observed_full_visible_verified: bool, requested_mutations: tuple[str, ...] = (),
) -> None:
    slot.validate()
    if requested_mutations:
        raise PoolStop("HH_RESUME_MUTATION_FORBIDDEN")
    if slot.state not in {SlotState.FROZEN_ACTIVE, SlotState.RESERVED_PRE_SEND}:
        raise PoolStop("HH_REUSE_REQUIRES_FROZEN_OR_RESERVED_PRE_SEND")
    if (slot.hh_resume_id != assignment.hh_resume_id
        or slot.hh_resume_id != actual_hh_resume_id
        or slot.title != actual_title
        or slot.full_visible_sha256 != assignment.full_visible_sha256
        or slot.full_visible_sha256 != actual_full_visible_sha256
        or slot.master_sha256 != master_sha256
        or not slot.full_visible_verified or not observed_full_visible_verified):
        raise PoolStop("FROZEN_HH_ID_OR_FULL_VISIBLE_DRIFT")


def require_materialization_approval(slot: SlotProof, *, allowed_exact_ids: frozenset[str]) -> None:
    slot.validate()
    if slot.state != SlotState.FREE_VERIFIED or slot.hh_resume_id not in allowed_exact_ids:
        raise PoolStop("EXACT_FREE_VERIFIED_ID_APPROVAL_REQUIRED")


def require_per_opp_cover(
    *, opp: str, vacancy_id: str, cover: str,
    editorial_review: Mapping[str, object] | None, observed_bound_cover: str,
) -> None:
    validate_cover_format(cover)
    verify_editorial_review(
        opportunity_id=opp, vacancy_id=vacancy_id, cover_text=cover,
        review=editorial_review,
    )
    if not cover or cover != observed_bound_cover:
        raise PoolStop("COVER_NOT_BOUND_EXACT")


def guard_many_opps_one_slot(
    assignments: tuple[FamilyAssignment, ...], *,
    frozen: SlotProof, observed_sha_by_opp: Mapping[str, str],
) -> None:
    if len(assignments) < 2 or len({a.opportunity_id for a in assignments}) != len(assignments):
        raise PoolStop("MULTI_OPP_PROOF_INVALID")
    if len({a.vacancy_id for a in assignments}) != len(assignments):
        raise PoolStop("MULTI_OPP_DUPLICATE_VACANCY")
    for a in assignments:
        guard_exact_immutable_readback(
            assignment=a, slot=frozen, actual_hh_resume_id=frozen.hh_resume_id,
            actual_title=frozen.title,
            actual_full_visible_sha256=observed_sha_by_opp.get(a.opportunity_id, ""),
            master_sha256=frozen.master_sha256, observed_full_visible_verified=True,
        )
