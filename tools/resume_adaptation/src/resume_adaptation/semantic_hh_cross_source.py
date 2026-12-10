"""#137 adverse HH applicant-detail vs current-vacancy response-state witness.

This is a diagnosis, NEVER an override of a server-side response blocker.
The applicant resume visibility policy is different from HH's per-vacancy
hiddenResumeIds. "modified" after a visibility edit is not moderator approval.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping

from .batch_execution import BatchSystemicStop


@dataclass(frozen=True, slots=True)
class HHContradictionProof:
    hh_id_ref: str
    vacancy_id: str
    resume_access_policy: str
    server_form_hidden: bool
    hh_form_response_impossible: bool
    form_candidate_count: int
    moderation_status_current: str
    moderator_approved_now: bool
    case: str
    ready_allowed: bool = False
    send_allowed: bool = False


def diagnose(
    *,
    raw_resume_id: str,
    vacancy_id: str,
    detail: Mapping[str, object],
    form: Mapping[str, object],
) -> HHContradictionProof:
    """Classify one current account/vacancy pair, validating both exact sources.

    Form input must be the authenticated HH inspect-form receipt. Detail must
    come from the exact resume GET, not from an accepted old receipt alone.
    """
    if (not isinstance(raw_resume_id, str)
        or not 16 <= len(raw_resume_id) <= 128
        or not isinstance(vacancy_id, str)
        or not vacancy_id.isascii() or not vacancy_id.isdecimal()
        or len(vacancy_id) < 6):
        raise BatchSystemicStop("HH_CROSS_SOURCE_EXACT_IDENTITIES_MISSING")
    fingerprint = "sha256:" + hashlib.sha256(raw_resume_id.encode()).hexdigest()
    refs = form.get("server_resume_refs")
    hidden = form.get("hidden_server_resume_refs")
    if (not isinstance(refs, list) or not isinstance(hidden, list)
        or fingerprint not in refs or len(refs) != len(set(refs))
        or not set(hidden).issubset(set(refs))
        or len(hidden) != len(set(hidden))
        or form.get("server_resume_count") != len(refs)
        or form.get("hidden_server_resume_count") != len(hidden)):
        raise BatchSystemicStop("HH_CROSS_SOURCE_FORM_IDENTITY_DRIFT")
    if not isinstance(detail.get("accessType"), list) or len(detail["accessType"]) != 1:
        raise BatchSystemicStop("HH_CROSS_SOURCE_ACCESS_TYPE_UNVERIFIED")
    access = detail["accessType"][0]
    if not isinstance(access, dict) or access.get("string") not in {
        "clients", "whitelist", "blacklist", "direct", "no_one"
    }:
        raise BatchSystemicStop("HH_CROSS_SOURCE_ACCESS_TYPE_UNVERIFIED")
    attributes = detail.get("_attributes")
    if (not isinstance(attributes, dict)
        or type(detail.get("isIncomplete")) is not bool
        or attributes.get("status") not in {"approved", "modified"}):
        raise BatchSystemicStop("HH_CROSS_SOURCE_MODERATION_OR_COMPLETION_UNPROVEN")
    if (form.get("already_applied") is not False
        or form.get("response_allowed") is not True
        or type(form.get("response_impossible")) is not bool
        or not isinstance(form.get("candidate_resume_count"), int)):
        raise BatchSystemicStop("HH_CROSS_SOURCE_RESPONSE_FLAGS_UNPROVEN")
    hidden_now = fingerprint in hidden
    status = attributes["status"]
    if detail["isIncomplete"]:
        case = "INCOMPLETE_NOT_ELIGIBLE"
    elif form["response_impossible"] or hidden_now or form["candidate_resume_count"] == 0:
        case = (
            "HH_FORM_EXCLUDES_CLIENTS_VISIBLE_COMPLETE_ID"
            if access["string"] == "clients" and hidden_now
            else "HH_FORM_NO_SELECTABLE_ID"
        )
    else:
        case = "FURTHER_EXACT_SELECTOR_BINDING_REQUIRED"
    return HHContradictionProof(
        hh_id_ref=fingerprint, vacancy_id=vacancy_id,
        resume_access_policy=access["string"],
        server_form_hidden=hidden_now,
        hh_form_response_impossible=form["response_impossible"],
        form_candidate_count=form["candidate_resume_count"],
        moderation_status_current=status,
        moderator_approved_now=status == "approved",
        case=case,
    )
