"""Fail-closed independently observed HH slot recycling transaction proofs.

Source-of-truth remains authenticated HH and original user authorization;
this module proves identity transitions, never performs an unverified retry,
and never deletes a historically submitted resume.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping

from .semantic_pool import PoolStop

_FINGERPRINT = "sha256:"


@dataclass(frozen=True, slots=True)
class ReplacementProof:
    retired_unused_id_ref: str
    created_draft_id_ref: str
    preserved_completed_count: int
    hh_card_count: int


def _current_cards(receipt: Mapping[str, object], *, expected_total: int) -> list[dict]:
    rows = receipt.get("rows")
    if (receipt.get("schema_version") != 2
        or receipt.get("complete_account_census") is not True
        or receipt.get("total_observed") != expected_total
        or not isinstance(rows, list) or len(rows) != expected_total):
        raise PoolStop("RECYCLING_AUTHENTICATED_HH_SNAPSHOT_REQUIRED")
    ids = [x.get("hh_resume_id") for x in rows]
    if (len(set(ids)) != len(ids)
        or any(not isinstance(i, str) or len(i) < 16 for i in ids)
        or any(type(x.get("unfinished")) is not bool for x in rows)):
        raise PoolStop("RECYCLING_HH_CARD_ID_OR_STATE_INVALID")
    return rows


def _ref(value: str) -> str:
    return _FINGERPRINT + hashlib.sha256(value.encode("ascii")).hexdigest()


def prove_one_unused_draft_deleted(
    before: Mapping[str, object], after: Mapping[str, object],
    *, allowlisted_original_draft_id: str,
    backup_id: str, expected_completed_count: int = 8,
) -> None:
    if not 8 <= expected_completed_count <= 19:
        raise PoolStop("RECYCLING_COMPLETED_BASELINE_INVALID")
    a = _current_cards(before, expected_total=20)
    b = _current_cards(after, expected_total=19)
    old = {x["hh_resume_id"] for x in a}
    new = {x["hh_resume_id"] for x in b}
    protected = {x["hh_resume_id"] for x in a if not x["unfinished"]}
    allowed = [x for x in a if x["hh_resume_id"] == allowlisted_original_draft_id]
    if (len(allowed) != 1 or allowed[0]["unfinished"] is not True
        or backup_id != allowlisted_original_draft_id
        or old - new != {allowlisted_original_draft_id}
        or new - old or not protected <= new
        or len(protected) != expected_completed_count
        or sum(not x["unfinished"] for x in b) != expected_completed_count
        or sum(x["unfinished"] for x in b) != 19 - expected_completed_count):
        raise PoolStop("RECYCLING_DELETE_WRONG_OR_HISTORIC_ID")


def prove_one_canonical_copy(
    after_delete: Mapping[str, object], after_copy: Mapping[str, object],
    *, retired_id: str, expected_completed_count: int = 8,
) -> str:
    if not 8 <= expected_completed_count <= 19:
        raise PoolStop("RECYCLING_COMPLETED_BASELINE_INVALID")
    a = _current_cards(after_delete, expected_total=19)
    b = _current_cards(after_copy, expected_total=20)
    old = {x["hh_resume_id"] for x in a}
    new = {x["hh_resume_id"] for x in b}
    added = new - old
    if (len(added) != 1 or old - new or retired_id in new
        or sum(not x["unfinished"] for x in a) != expected_completed_count
        or sum(not x["unfinished"] for x in b) != expected_completed_count
        or sum(x["unfinished"] for x in b) != 20 - expected_completed_count):
        raise PoolStop("RECYCLING_CANONICAL_COPY_AMBIGUOUS")
    unique = next(iter(added))
    if next(x for x in b if x["hh_resume_id"] == unique)["unfinished"] is not True:
        raise PoolStop("RECYCLING_NEW_COPY_NOT_UNSENT_DRAFT")
    return unique


def prove_roundtrip_from_independent_hh_readback(
    before: Mapping[str, object], after_copy: Mapping[str, object],
    *, retired_original_draft_id: str, saved_original_backup_id: str,
    expected_completed_count: int = 8,
) -> ReplacementProof:
    """Recover from untrusted transport status via authoritative before/after."""
    if not 8 <= expected_completed_count <= 19:
        raise PoolStop("RECYCLING_COMPLETED_BASELINE_INVALID")
    a = _current_cards(before, expected_total=20)
    b = _current_cards(after_copy, expected_total=20)
    old = {x["hh_resume_id"] for x in a}
    new = {x["hh_resume_id"] for x in b}
    gone = old - new
    added = new - old
    protected = {x["hh_resume_id"] for x in a if not x["unfinished"]}
    original = [x for x in a if x["hh_resume_id"] == retired_original_draft_id]
    if (len(original) != 1 or original[0]["unfinished"] is not True
        or saved_original_backup_id != retired_original_draft_id
        or gone != {retired_original_draft_id} or len(added) != 1
        or not protected <= new or len(protected) != expected_completed_count
        or sum(not x["unfinished"] for x in b) != expected_completed_count
        or sum(x["unfinished"] for x in b) != 20 - expected_completed_count
        or any(x["hh_resume_id"] in added and x["unfinished"] is not True for x in b)):
        raise PoolStop("RECYCLING_ROUNDTRIP_UNPROVEN_NO_RETRY")
    new_id = next(iter(added))
    return ReplacementProof(
        _ref(retired_original_draft_id), _ref(new_id),
        expected_completed_count, 20,
    )


def prove_one_exact_title_change(
    before: Mapping[str, object], after: Mapping[str, object],
    *, new_copy_id: str, expected_title: str,
) -> None:
    a = _current_cards(before, expected_total=20)
    b = _current_cards(after, expected_total=20)
    old = {x["hh_resume_id"] for x in a}
    new = {x["hh_resume_id"] for x in b}
    target = [x for x in b if x["hh_resume_id"] == new_copy_id]
    unchanged = {
        x["hh_resume_id"]: (x["title"], x["unfinished"])
        for x in a if x["hh_resume_id"] != new_copy_id
    }
    remaining = {
        x["hh_resume_id"]: (x["title"], x["unfinished"])
        for x in b if x["hh_resume_id"] != new_copy_id
    }
    if (old != new or unchanged != remaining or len(target) != 1
        or target[0]["unfinished"] is not True
        or target[0]["title"] != expected_title):
        raise PoolStop("RECYCLING_TITLE_OR_OTHER_HH_CARD_DRIFT")
