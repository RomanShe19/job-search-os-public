"""#137 exact-ID HH draft reuse authority from an explicit all-time user assertion.

This does not alter HH. Never infer never-used from unpublished/grey state
alone; only the intersection of verified 20-card inventory, explicit signed-
off scope, current HH proof, and previously submitted ID checks qualifies.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from .semantic_pool import PoolStop, SlotState

_ID = re.compile(r"^[a-f0-9]{16,64}$")
_SNAPSHOT_PROOF = "HH_PROFILE_ME_AUTHENTICATED_GET_ONLY"
_ATTESTATION = "USER_EXPLICIT_ALL_TIME_NEVER_USED_12_SCREENSHOT_DRAFTS_2026-10-08"
_USER_SCOPE = "TWELVE_UNFINISHED_RESUMES_ON_USER_SCREENSHOT"


@dataclass(frozen=True, slots=True)
class DraftAuthority:
    hh_resume_id: str
    title: str
    evidence: str
    state: SlotState
    first_used_opp: None = None

    @property
    def fingerprint(self) -> str:
        return "sha256:" + hashlib.sha256(self.hh_resume_id.encode("ascii")).hexdigest()


def classify_attested_drafts(
    cards_receipt: Mapping[str, Any],
    *, user_attestation: str,
    user_scope: str,
    screenshot_exact_id_refs: frozenset[str],
    frozen_or_historic_id_refs: frozenset[str] = frozenset(),
) -> tuple[DraftAuthority, ...]:
    """Return allowlisted identities, not permissions for unscoped edits."""
    if user_attestation != _ATTESTATION or user_scope != _USER_SCOPE:
        raise PoolStop("ALL_TIME_EXACT_USER_ATTESTATION_REQUIRED")
    if (cards_receipt.get("schema_version") != 2
        or cards_receipt.get("complete_account_census") is not True
        or cards_receipt.get("total_observed") != 20
        or cards_receipt.get("complete_count") != 8
        or cards_receipt.get("unfinished_count") != 12
        or cards_receipt.get("hh_mutations") != 0):
        raise PoolStop("CURRENT_20_CARD_HH_RECEIPT_NOT_VERIFIED")
    rows = cards_receipt.get("rows")
    if not isinstance(rows, list) or len(rows) != 20:
        raise PoolStop("EXACT_20_HH_IDS_NOT_AVAILABLE")
    ids = [r.get("hh_resume_id") for r in rows]
    if any(not isinstance(i, str) or not _ID.fullmatch(i) for i in ids):
        raise PoolStop("HH_CARD_ID_INVALID")
    if len(set(ids)) != 20:
        raise PoolStop("HH_CARD_ID_NOT_UNIQUE")
    drafts: list[DraftAuthority] = []
    for row in rows:
        if type(row.get("unfinished")) is not bool:
            raise PoolStop("HH_CARD_COMPLETION_STATE_UNPROVEN")
        title = row.get("title")
        if not isinstance(title, str) or not title.strip():
            raise PoolStop("HH_CARD_TITLE_INVALID")
        rid = row["hh_resume_id"]
        fingerprint = "sha256:" + hashlib.sha256(rid.encode("ascii")).hexdigest()
        if fingerprint in frozen_or_historic_id_refs:
            if row["unfinished"]:
                raise PoolStop("HISTORICAL_SENT_HH_ID_MUST_NOT_BE_REUSED")
            continue
        if row["unfinished"]:
            drafts.append(DraftAuthority(
                hh_resume_id=rid, title=title,
                evidence=_ATTESTATION + "+AUTHENTICATED_EXACT_HH_ID",
                state=SlotState.FREE_VERIFIED,
            ))
    if len(drafts) != 12 or len({i.hh_resume_id for i in drafts}) != 12:
        raise PoolStop("ATTESTED_SCREENSHOT_12_ID_SCOPE_DRIFT")
    if (len(screenshot_exact_id_refs) != 12
        or not all(re.fullmatch(r"sha256:[0-9a-f]{64}", ref)
                   for ref in screenshot_exact_id_refs)
        or {d.fingerprint for d in drafts} != screenshot_exact_id_refs):
        raise PoolStop("SCREENSHOT_EXACT_TWELVE_ID_BINDING_MISMATCH")
    if any(row["hh_resume_id"] == d.hh_resume_id and not row["unfinished"]
           for row in rows for d in drafts):
        raise PoolStop("COMPLETED_HH_RESUME_CLASSIFIED_FREE")
    return tuple(drafts)


def exact_draft_edit_authority(
    draft: DraftAuthority, *,
    latest_receipt: Mapping[str, Any],
    expected_unmodified_title: str,
    selected_exact_id: str,
    screenshot_exact_id_refs: frozenset[str],
) -> None:
    """Check exact original screenshot ID against current HH before each write.

    A newly created replacement ID is never silently authorized by the
    original screenshot attestation; it needs separate positive provenance.
    """
    if (draft.fingerprint not in screenshot_exact_id_refs
        or len(screenshot_exact_id_refs) != 12
        or draft.hh_resume_id != selected_exact_id
        or draft.title != expected_unmodified_title
        or draft.state is not SlotState.FREE_VERIFIED):
        raise PoolStop("EXACT_DRAFT_PRE_WRITE_IDENTITY_DRIFT")
    if (latest_receipt.get("schema_version") != 2
        or latest_receipt.get("complete_account_census") is not True
        or latest_receipt.get("hh_mutations") != 0
        or latest_receipt.get("total_observed") not in {19, 20}
        or not isinstance(latest_receipt.get("rows"), list)):
        raise PoolStop("CURRENT_HH_PRE_WRITE_RECEIPT_INVALID")
    rows = latest_receipt["rows"]
    ids = [r.get("hh_resume_id") for r in rows]
    if (len(set(ids)) != len(rows)
        or any(not isinstance(i, str) or not _ID.fullmatch(i) for i in ids)):
        raise PoolStop("HH_PRE_WRITE_INVENTORY_ID_DRIFT")
    current = [r for r in rows if r["hh_resume_id"] == selected_exact_id]
    if (len(current) != 1 or current[0].get("unfinished") is not True
        or current[0].get("title") != draft.title):
        raise PoolStop("EXACT_DRAFT_PRE_WRITE_IDENTITY_DRIFT")


def authority_receipt(drafts: tuple[DraftAuthority, ...]) -> dict[str, object]:
    if len(drafts) != 12:
        raise PoolStop("TWELVE_ATTESTED_DRAFTS_REQUIRED")
    return {
        "schema_version": 1,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "source": _SNAPSHOT_PROOF,
        "user_attestation": _ATTESTATION,
        "user_scope": _USER_SCOPE,
        "classification": "USER_ATTESTED_FREE_VERIFIED",
        "limitations": "NO_INDEPENDENT_ALL_TIME_HH_NEGOTIATION_PROOF",
        "drafts": [
            {"hh_resume_id": x.hh_resume_id, "title": x.title,
             "hh_id_fingerprint": x.fingerprint,
             "state": x.state.value, "evidence": x.evidence}
            for x in drafts
        ],
        "draft_count": 12,
        "protected_completed_ids": 8,
        "hh_mutations": 0,
        "application_submits": 0,
    }
