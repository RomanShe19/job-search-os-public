"""Synthetic adversarial checks for #137 live-read receipts (no writes)."""
import hashlib
from datetime import datetime, timezone

import pytest

from resume_adaptation.semantic_inventory import reconcile_census_with_forms
from resume_adaptation.semantic_preflight import bounded_real_preflight


def test_20_slots_reconcile_8_hidden_12_unfinished_not_free():
    ids = [f"{x:032x}" for x in range(1, 9)]
    refs = ["sha256:" + hashlib.sha256(i.encode()).hexdigest() for i in ids]
    census = {"complete_account_census": True,
              "rows": [{"hh_resume_id": i} for i in ids]}
    form = {
        "server_resume_refs": refs, "hidden_server_resume_refs": list(reversed(refs)),
        "server_resume_count": 8, "hidden_server_resume_count": 8,
        "unfinished_resume_count": 12, "response_impossible": True,
        "pre_submit_blocker": "APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN",
    }
    forms = {"checks": 2, "stop_reason": None,
             "rows": [{"status": "SKIPPED_NOT_ELIGIBLE",
                       "reason": "HH_RESPONSE_NOT_POSSIBLE", "form": form},
                      {"status": "SKIPPED_NOT_ELIGIBLE",
                       "reason": "HH_RESPONSE_NOT_POSSIBLE", "form": form}]}
    result = reconcile_census_with_forms(census, forms)
    assert result["account_slot_count"] == 20
    assert result["safe_free_verified"] == 0
    assert result["unfinished_unverified_count"] == 12
    assert result["visibility_setting_inferred"] is False
    assert result["moderation_status_inferred"] is False
    assert result["hidden_source"] == "HH_FORM_INITIAL_STATE_HIDDEN_RESUME_IDS"
    assert result["published_state"] == "ALL_KNOWN_COMPLETE_FORM_SERVER_HIDDEN"
    altered = dict(form, hidden_server_resume_refs=refs[:-1])
    forms["rows"][0] = {**forms["rows"][0], "form": altered}
    with pytest.raises(ValueError, match="VISIBILITY_DRIFT"):
        reconcile_census_with_forms(census, forms)
    forms["rows"][0] = {**forms["rows"][0], "form": form}
    altered2 = dict(form, unfinished_resume_count=11)
    forms["rows"][1] = {**forms["rows"][1], "form": altered2}
    with pytest.raises(ValueError, match="COUNT_DRIFT"):
        reconcile_census_with_forms(census, forms)


def sample():
    opps = ("OPP-0042", "OPP-0057")
    rowbase = {
        "source_class": "hh.ru", "priority": "P1",
        "geography_fit": "Подходит", "russia_fit": "Не требуется",
        "vacancy_status": "Активна", "search_scope": "Входит",
        "allowed": "Допущена", "fit_decision": "Откликаться",
        "duplicate_status": "Не дубль", "stage": "К отклику",
        "sent_date": None,
    }
    rows = [
        {**rowbase, "opportunity_id": opps[0], "url": "https://hh.ru/vacancy/136958019"},
        {**rowbase, "opportunity_id": opps[1], "url": "https://hh.ru/vacancy/136281071"},
    ]
    pipeline = {"source": "GOOGLE_SHEETS_CONNECTOR_LIVE_READ",
                "spreadsheet_id": "EXAMPLE_PIPELINE_SPREADSHEET_ID",
                "sheet": "Pipeline", "sheet_id": 860219,
                "records": rows, "applicationlog_opp_ids": []}
    obs = datetime.now(timezone.utc).isoformat()
    fresh = {"mode": "READ_ONLY", "checks": 2, "stop_reason": None,
             "rows": [
                 {"opportunity_id": opps[0], "vacancy_id": "136958019",
                  "url": rows[0]["url"], "title": "Менеджер IT-проектов",
                  "observed_at": obs, "evidence_status": "LIVE"},
                 {"opportunity_id": opps[1], "vacancy_id": "136281071",
                  "url": rows[1]["url"], "title": None,
                  "evidence_status": None, "terminal_status": "ARCHIVED",
                  "terminal_reason": "BROWSER_ACCESS_RESTRICTED"},
             ]}
    forms = {"checks": 2, "stop_reason": None,
             "rows": [
                 {"opportunity_id": opps[0], "vacancy_id": "136958019",
                  "status": "SKIPPED_NOT_ELIGIBLE",
                  "reason": "HH_RESPONSE_NOT_POSSIBLE",
                  "form": {"vacancy_title": "Менеджер IT-проектов",
                           "already_applied": False, "response_impossible": True,
                           "server_resume_count": 8, "hidden_server_resume_count": 8,
                           "unfinished_resume_count": 12,
                           "pre_submit_blocker": "APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN"}},
                 {"opportunity_id": opps[1], "vacancy_id": "136281071",
                  "status": "SKIPPED_NOT_ELIGIBLE", "reason": "NOT_LIVE"},
             ]}
    return opps, pipeline, fresh, forms


def test_real_preflight_receipt_cannot_claim_ready_or_hstq():
    opps, pipeline, fresh, forms = sample()
    result = bounded_real_preflight(
        pipeline=pipeline, freshness=fresh, forms=forms,
        opps=opps, run_id="issue137-test",
    )
    assert result["status"] == "PARTIAL" and result["checked"] == 2
    assert result["hh_live"] == 1
    assert result["blocked_hidden"] == 0
    assert result["initial_state_hidden_unverified"] == 1
    assert result["items"][0]["status"] == "BLOCKED_ITEM_LOCAL"
    assert result["items"][0]["reason"] == "HH_UI_SELECTOR_UNVERIFIED"
    assert result["items"][0]["user_interface_verified"] is False
    assert result["items"][0]["visibility_setting_inferred"] is False
    assert result["items"][0]["moderation_status_inferred"] is False
    assert result["not_live_or_restricted"] == 1
    assert result["ready"] == 0 and result["hstq_readback_count"] == 0
    assert result["hh_resume_writes"] == 0 and result["application_submits"] == 0


def test_history_and_stale_eligibility_are_not_bypassed():
    opps, pipeline, fresh, forms = sample()
    pipeline["applicationlog_opp_ids"] = ["OPP-0042"]
    result = bounded_real_preflight(pipeline=pipeline, freshness=fresh, forms=forms,
                                    opps=opps, run_id="issue137-test")
    assert result["items"][0]["reason"] == "HISTORICAL_SUBMISSION_OR_STAGE"
    pipeline["applicationlog_opp_ids"] = []
    fresh["rows"][0]["vacancy_id"] = "999999999"
    stop = bounded_real_preflight(pipeline=pipeline, freshness=fresh, forms=forms,
                                  opps=opps, run_id="issue137-test")
    assert stop["status"] == "STOPPED_SAFE"
    assert stop["ready"] == 0


def test_live_eligible_form_only_blocks_if_materialized_family_not_verified():
    opps, pipeline, fresh, forms = sample()
    forms["rows"][0] = {
        "opportunity_id": opps[0], "vacancy_id": "136958019",
        "status": "ELIGIBLE",
        "form": {"vacancy_title": "Менеджер IT-проектов"}}
    result = bounded_real_preflight(
        pipeline=pipeline, freshness=fresh, forms=forms,
        opps=opps, run_id="issue137-test",
    )
    assert result["status"] == "PARTIAL"
    assert result["items"][0]["reason"] == "IMMUTABLE_FAMILY_AND_HSTQ_ADAPTER_NOT_VERIFIED"
    assert result["ready"] == 0


def test_duplicate_opps_and_unknown_source_are_stopped():
    opps, pipeline, fresh, forms = sample()
    with pytest.raises(ValueError, match="BOUNDED_OPP_SCOPE_INVALID"):
        bounded_real_preflight(pipeline=pipeline, freshness=fresh, forms=forms,
                               opps=(opps[0], opps[0]), run_id="issue137-test")
    pipeline["source"] = "UNVERIFIED_OFFLINE_COPY"
    with pytest.raises(ValueError, match="LIVE_SHEETS_CONNECTOR_SNAPSHOT_REQUIRED"):
        bounded_real_preflight(pipeline=pipeline, freshness=fresh, forms=forms,
                               opps=opps, run_id="issue137-test")
