"""Adversarial exact screenshot scope, consent and historical HH ID immutability."""
import hashlib

import pytest

from resume_adaptation.semantic_pool import PoolStop, SlotState
from resume_adaptation.semantic_slot_authority import (
    authority_receipt, classify_attested_drafts, exact_draft_edit_authority,
)

ACK = "USER_EXPLICIT_ALL_TIME_NEVER_USED_12_SCREENSHOT_DRAFTS_2026-10-08"
SCOPE = "TWELVE_UNFINISHED_RESUMES_ON_USER_SCREENSHOT"


def census():
    return {
        "schema_version": 2, "complete_account_census": True,
        "total_observed": 20, "complete_count": 8, "unfinished_count": 12,
        "hh_mutations": 0,
        "rows": [
            {"hh_resume_id": f"{i + 1:040x}", "title": f"draft-or-complete-{i}",
             "unfinished": i >= 8} for i in range(20)
        ],
    }


def original_refs(source):
    return frozenset(
        "sha256:" + hashlib.sha256(r["hh_resume_id"].encode()).hexdigest()
        for r in source["rows"] if r["unfinished"]
    )


def classify(source):
    return classify_attested_drafts(
        source, user_attestation=ACK, user_scope=SCOPE,
        screenshot_exact_id_refs=original_refs(census()),
    )


def test_only_exact_twelve_user_attested_drafts_are_free():
    source = census()
    drafts = classify(source)
    assert len(drafts) == 12
    assert all(x.state is SlotState.FREE_VERIFIED for x in drafts)
    assert set(x.hh_resume_id for x in drafts) == {
        f"{i + 1:040x}" for i in range(8, 20)
    }
    assert authority_receipt(drafts)["hh_mutations"] == 0
    exact_draft_edit_authority(
        drafts[0], latest_receipt=source,
        screenshot_exact_id_refs=original_refs(source),
        expected_unmodified_title=drafts[0].title,
        selected_exact_id=drafts[0].hh_resume_id,
    )


def test_recent_non_use_not_the_all_time_user_authority():
    with pytest.raises(PoolStop, match="ALL_TIME_EXACT"):
        classify_attested_drafts(
            census(), user_attestation="NO_SEND_IN_RECENT_MONTHS", user_scope=SCOPE,
            screenshot_exact_id_refs=original_refs(census()),
        )
    with pytest.raises(PoolStop, match="ALL_TIME_EXACT"):
        classify_attested_drafts(
            census(), user_attestation=ACK, user_scope="ALL_RESUMES",
            screenshot_exact_id_refs=original_refs(census()),
        )


def test_historically_sent_or_changed_card_blocks():
    source = census()
    ref = "sha256:" + hashlib.sha256(source["rows"][8]["hh_resume_id"].encode()).hexdigest()
    with pytest.raises(PoolStop, match="HISTORICAL_SENT"):
        classify_attested_drafts(
            source, user_attestation=ACK, user_scope=SCOPE,
            screenshot_exact_id_refs=original_refs(source),
            frozen_or_historic_id_refs=frozenset({ref}),
        )
    source["rows"][8]["unfinished"] = False
    with pytest.raises(PoolStop, match="ATTESTED_SCREENSHOT_12_ID_SCOPE_DRIFT"):
        classify(source)


def test_recycled_new_id_never_inherits_screenshot_authority():
    source = census()
    original = original_refs(source)
    source["rows"][8]["hh_resume_id"] = "f" * 38
    with pytest.raises(PoolStop, match="SCREENSHOT_EXACT_TWELVE_ID_BINDING_MISMATCH"):
        classify_attested_drafts(
            source, user_attestation=ACK, user_scope=SCOPE,
            screenshot_exact_id_refs=original,
        )


def test_exact_unchanged_screenshot_draft_only_before_write():
    source = census()
    drafts = classify(source)
    changed = census()
    changed["rows"][8]["title"] = "CHANGED"
    with pytest.raises(PoolStop, match="EXACT_DRAFT_PRE_WRITE_IDENTITY_DRIFT"):
        exact_draft_edit_authority(
            drafts[0], latest_receipt=changed,
            screenshot_exact_id_refs=original_refs(source),
            expected_unmodified_title=drafts[0].title,
            selected_exact_id=drafts[0].hh_resume_id,
        )
    current = census()
    current["rows"] = current["rows"][:8] + current["rows"][9:]
    current["total_observed"] = 19
    current["unfinished_count"] = 11
    exact_draft_edit_authority(
        drafts[1], latest_receipt=current,
        screenshot_exact_id_refs=original_refs(source),
        expected_unmodified_title=drafts[1].title,
        selected_exact_id=drafts[1].hh_resume_id,
    )
