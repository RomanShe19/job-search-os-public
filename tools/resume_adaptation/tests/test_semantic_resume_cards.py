"""Offline adversarial parsing of 20-slot HH profile cards."""
import hashlib
import pytest

from resume_adaptation.semantic_resume_cards import HHCardParseError, parse_hh_resume_cards
from resume_adaptation.semantic_inventory import census, reconcile_census_with_forms


def card(id_num: int, *, draft: bool, title: str = "Менеджер IT-проектов") -> str:
    resume_id = f"{id_num:040x}"
    key = "resume-delete" if draft else "resume-update-button"
    return (
        '<div data-qa="resume"><a data-qa="resume-card-link-' + resume_id + '">'
        '<div data-qa="resume-title">' + title + '</div></a>'
        '<button data-qa="' + key + '">action</button>'
        '</div>'
    )


def page() -> str:
    return '<body data-qa="applicantresumes">' + "".join(
        card(i + 1, draft=i >= 8) for i in range(20)
    ) + '</body>'


def test_twenty_resume_cards_eight_complete_twelve_unfinished():
    cards = parse_hh_resume_cards(page())
    assert len(cards) == 20
    assert sum(c.unfinished for c in cards) == 12
    assert all(c.resume_id for c in cards)


def test_unknown_state_missing_id_duplicate_or_overcap_fail_closed():
    with pytest.raises(HHCardParseError, match="STATE_UNPROVEN"):
        parse_hh_resume_cards('<div data-qa="resume"><a data-qa="resume-card-link-'
                              + "a" * 40 + '"><div data-qa="resume-title">A</div></a></div>')
    duplicate = card(1, draft=True) * 2
    with pytest.raises(HHCardParseError, match="COUNT_OR_ID_UNPROVEN"):
        parse_hh_resume_cards(duplicate)
    with pytest.raises(HHCardParseError, match="COUNT_OR_ID_UNPROVEN"):
        parse_hh_resume_cards(page() + card(21, draft=True))


class FakeHH:
    def capture(self, url):
        raise AssertionError("This pure test must never access HH")


def test_card_only_census_observes_twenty_without_detail_get(monkeypatch):
    calls = []
    def fake_get(fetcher, *, url, path, require_inventory_marker):
        calls.append(url)
        return page()
    monkeypatch.setattr(
        "resume_adaptation.semantic_inventory._capture_authenticated", fake_get,
    )
    snapshot = census(FakeHH(), include_details=False)
    assert len(calls) == 1
    assert snapshot["schema_version"] == 2
    assert snapshot["total_observed"] == 20
    assert snapshot["details_read"] == 0
    assert snapshot["complete_count"] == 8
    assert snapshot["unfinished_count"] == 12
    assert snapshot["free_verified"] == 0
    assert snapshot["unknown_hold"] == 20


def test_reconcile_live_twenty_census_with_eleven_hidden_form_receipts():
    inventory = census_from_fake()
    complete = [r for r in inventory["rows"] if not r["unfinished"]]
    refs = ["sha256:" + hashlib.sha256(r["hh_resume_id"].encode()).hexdigest()
            for r in complete]
    form = dict(server_resume_refs=refs, hidden_server_resume_refs=refs,
                server_resume_count=8, hidden_server_resume_count=8,
                unfinished_resume_count=12, response_impossible=True,
                pre_submit_blocker="APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN")
    forms = dict(checks=11, stop_reason=None, rows=[
        {"status": "SKIPPED_NOT_ELIGIBLE",
         "reason": "HH_RESPONSE_NOT_POSSIBLE", "form": form}
        for _ in range(11)
    ])
    result = reconcile_census_with_forms(inventory, forms)
    assert result["all_twenty_ids_observed"] is True
    assert result["account_slot_count"] == 20
    assert result["safe_free_verified"] == 0


def census_from_fake():
    cards = parse_hh_resume_cards(page())
    return {
        "complete_account_census": True,
        "rows": [{"hh_resume_id": c.resume_id, "unfinished": c.unfinished}
                 for c in cards],
    }
