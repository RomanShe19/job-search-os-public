"""Adversarial exact unused-draft delete/copy/title transitions; no HH writes."""
import pytest

from resume_adaptation.semantic_pool import PoolStop
from resume_adaptation.semantic_recycle_transaction import (
    prove_one_unused_draft_deleted, prove_one_canonical_copy,
    prove_one_exact_title_change, prove_roundtrip_from_independent_hh_readback,
)


def initial():
    return dict(
        schema_version=2, complete_account_census=True, total_observed=20,
        complete_count=8, unfinished_count=12,
        rows=[{"hh_resume_id": f"{i+1:038x}", "title": f"Title {i}",
               "unfinished": i >= 8} for i in range(20)],
    )


def after_delete():
    before = initial()
    before["rows"] = [x for i, x in enumerate(before["rows"]) if i != 10]
    before["total_observed"] = 19
    before["unfinished_count"] = 11
    return before


def copied():
    snapshot = after_delete()
    snapshot["rows"].append({
        "hh_resume_id": "f" * 38,
        "title": "Должность не указана",
        "unfinished": True,
    })
    snapshot["total_observed"] = 20
    snapshot["unfinished_count"] = 12
    return snapshot


def test_authenticated_exact_delete_copy_and_one_title():
    before = initial()
    target = before["rows"][10]["hh_resume_id"]
    deleted = after_delete()
    after = copied()
    prove_one_unused_draft_deleted(
        before, deleted, allowlisted_original_draft_id=target, backup_id=target)
    assert prove_one_canonical_copy(deleted, after, retired_id=target) == "f" * 38
    roundtrip = prove_roundtrip_from_independent_hh_readback(
        before, after, retired_original_draft_id=target, saved_original_backup_id=target,
    )
    assert roundtrip.preserved_completed_count == 8
    assert roundtrip.hh_card_count == 20
    titled = copied()
    titled["rows"][-1]["title"] = "Менеджер IT-проектов"
    prove_one_exact_title_change(
        after, titled, new_copy_id="f" * 38, expected_title="Менеджер IT-проектов")


def test_wrong_delete_or_historical_id_stops():
    before = initial()
    target = before["rows"][10]["hh_resume_id"]
    with pytest.raises(PoolStop, match="WRONG_OR_HISTORIC"):
        prove_one_unused_draft_deleted(
            before, after_delete(),
            allowlisted_original_draft_id=before["rows"][0]["hh_resume_id"],
            backup_id=before["rows"][0]["hh_resume_id"])
    with pytest.raises(PoolStop, match="WRONG_OR_HISTORIC"):
        prove_one_unused_draft_deleted(
            before, after_delete(), allowlisted_original_draft_id=target,
            backup_id=before["rows"][9]["hh_resume_id"])


def test_copy_delta_or_existing_complete_mutation_blocks():
    source = after_delete()
    target = initial()["rows"][10]["hh_resume_id"]
    manipulated = copied()
    manipulated["rows"][-1]["unfinished"] = False
    with pytest.raises(PoolStop, match="CANONICAL_COPY_AMBIGUOUS"):
        prove_one_canonical_copy(source, manipulated, retired_id=target)
    manipulated = copied()
    manipulated["rows"][0]["hh_resume_id"] = "a" * 38
    with pytest.raises(PoolStop, match="CANONICAL_COPY_AMBIGUOUS"):
        prove_one_canonical_copy(source, manipulated, retired_id=target)
    with pytest.raises(PoolStop, match="ROUNDTRIP_UNPROVEN"):
        prove_roundtrip_from_independent_hh_readback(
            initial(), manipulated,
            retired_original_draft_id=target, saved_original_backup_id=target)


def test_non_target_card_title_or_stage_change_blocks():
    before = copied()
    after = copied()
    after["rows"][0]["title"] = "MUTATED HISTORIC RESUME"
    with pytest.raises(PoolStop, match="OTHER_HH_CARD_DRIFT"):
        prove_one_exact_title_change(
            before, after, new_copy_id="f" * 38, expected_title="Менеджер IT-проектов")
    after = copied()
    after["rows"][-1]["title"] = "Менеджер IT-проектов"
    after["rows"][-1]["unfinished"] = False
    with pytest.raises(PoolStop, match="OTHER_HH_CARD_DRIFT"):
        prove_one_exact_title_change(
            before, after, new_copy_id="f" * 38, expected_title="Менеджер IT-проектов")



def test_second_semantic_recycle_preserves_all_nine_previously_completed_hh_ids():
    """Second family needs 9 -> 9 completion preservation, not hard-coded 8."""
    before = initial()
    before["rows"][8]["unfinished"] = False
    before["complete_count"] = 9
    before["unfinished_count"] = 11
    target = before["rows"][10]["hh_resume_id"]

    deleted = after_delete()
    deleted["rows"][8]["unfinished"] = False
    deleted["complete_count"] = 9
    deleted["unfinished_count"] = 10

    after = copied()
    after["rows"][8]["unfinished"] = False
    after["complete_count"] = 9
    after["unfinished_count"] = 11

    prove_one_unused_draft_deleted(
        before, deleted, allowlisted_original_draft_id=target, backup_id=target,
        expected_completed_count=9,
    )
    assert prove_one_canonical_copy(
        deleted, after, retired_id=target,
        expected_completed_count=9,
    ) == "f" * 38
    roundtrip = prove_roundtrip_from_independent_hh_readback(
        before, after, retired_original_draft_id=target,
        saved_original_backup_id=target, expected_completed_count=9,
    )
    assert roundtrip.preserved_completed_count == 9
    assert roundtrip.hh_card_count == 20

    with pytest.raises(PoolStop, match="WRONG_OR_HISTORIC"):
        prove_one_unused_draft_deleted(
            before, deleted, allowlisted_original_draft_id=target, backup_id=target,
            expected_completed_count=8,
        )
    with pytest.raises(PoolStop, match="ROUNDTRIP_UNPROVEN"):
        prove_roundtrip_from_independent_hh_readback(
            before, after, retired_original_draft_id=target,
            saved_original_backup_id=target, expected_completed_count=8,
        )
