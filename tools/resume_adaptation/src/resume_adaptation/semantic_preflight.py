"""#137 real bounded PREPARE_ONLY preflight using current HH and Sheets reads.

This stage has no write adapter: it observes actual eligibility, records
item-local blockers and never falsely advances to READY or H/S/T/Q PASS.
"""
from __future__ import annotations

import re
from .batch_execution import (
    BatchItemBlock, BatchSystemicStop, _fresh_date, _local_eligible, exact_vacancy_id,
)
from .hh_strict_resume import normalize_target_title


def bounded_real_preflight(
    *, pipeline: dict, freshness: dict, forms: dict,
    opps: tuple[str, ...], run_id: str,
    max_candidates: int = 13,
) -> dict[str, object]:
    if not (1 <= len(opps) <= max_candidates <= 13
            and len(set(opps)) == len(opps)
            and all(re.fullmatch(r"OPP-[0-9]{4,}", x) for x in opps)):
        raise ValueError("BOUNDED_OPP_SCOPE_INVALID")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,100}", run_id):
        raise ValueError("RUN_ID_INVALID")
    if (pipeline.get("source") != "GOOGLE_SHEETS_CONNECTOR_LIVE_READ"
        or pipeline.get("sheet") != "Pipeline"
        or pipeline.get("sheet_id") != 860219
        or pipeline.get("spreadsheet_id") != "EXAMPLE_PIPELINE_SPREADSHEET_ID"):
        raise ValueError("LIVE_SHEETS_CONNECTOR_SNAPSHOT_REQUIRED")
    if (freshness.get("mode") != "READ_ONLY"
        or freshness.get("checks") != len(freshness.get("rows", []))
        or freshness.get("stop_reason") is not None
        or forms.get("checks") != len(forms.get("rows", []))
        or forms.get("stop_reason") is not None):
        raise ValueError("LIVE_HH_RECEIPT_INCOMPLETE_OR_STOPPED")
    index: dict[str, list[dict]] = {}
    for record in pipeline["records"]:
        index.setdefault(record["opportunity_id"], []).append(record)
    current_jds: dict[str, list[dict]] = {}
    hh_forms: dict[str, list[dict]] = {}
    for record in freshness["rows"]:
        current_jds.setdefault(record["opportunity_id"], []).append(record)
    for record in forms["rows"]:
        hh_forms.setdefault(record["opportunity_id"], []).append(record)
    submitted = set(pipeline.get("applicationlog_opp_ids", []))
    items: list[dict[str, object]] = []
    seen_vacancy: set[str] = set()
    systemic: str | None = None
    for opp in opps:
        item: dict[str, object] = {"opportunity_id": opp}
        try:
            rows = index.get(opp, [])
            if len(rows) != 1:
                raise BatchSystemicStop("PIPELINE_OPP_NOT_UNIQUE")
            row = rows[0]
            if opp in submitted or row.get("sent_date") or row.get("stage") not in ("", "К отклику"):
                item.update(status="SKIPPED", reason="HISTORICAL_SUBMISSION_OR_STAGE")
                items.append(item)
                continue
            if reason := _local_eligible(row):
                item.update(status="SKIPPED", reason=reason)
                items.append(item)
                continue
            vacancy_id = exact_vacancy_id(row)
            item["vacancy_id"] = vacancy_id
            if vacancy_id in seen_vacancy:
                raise BatchSystemicStop("DUPLICATE_VACANCY_IDS")
            seen_vacancy.add(vacancy_id)
            jd_list = current_jds.get(opp, [])
            form_list = hh_forms.get(opp, [])
            if len(jd_list) != 1 or len(form_list) != 1:
                raise BatchSystemicStop("LIVE_OPP_EVIDENCE_NOT_UNIQUE")
            jd, form = jd_list[0], form_list[0]
            if (jd.get("vacancy_id") != vacancy_id or jd.get("url") != row["url"]
                or form.get("vacancy_id") != vacancy_id):
                raise BatchSystemicStop("CROSS_SOURCE_HH_VACANCY_ID_DRIFT")
            if jd.get("evidence_status") != "LIVE":
                item.update(status="SKIPPED_NOT_ELIGIBLE",
                            reason="HH_NOT_LIVE_OR_BROWSER_ACCESS_RESTRICTED",
                            terminal_status=jd.get("terminal_status"),
                            terminal_reason=jd.get("terminal_reason"))
            else:
                _fresh_date(jd)
                live_title = jd.get("title")
                observed_title = (form.get("form") or {}).get("vacancy_title")
                if (not isinstance(live_title, str)
                    or not isinstance(observed_title, str)
                    or normalize_target_title(live_title)
                    != normalize_target_title(observed_title)):
                    raise BatchSystemicStop("FORM_JD_TITLE_DRIFT")
                if form.get("status") == "SKIPPED_ALREADY_SUBMITTED":
                    item.update(status="SKIPPED_ALREADY_SUBMITTED", reason="HH_ALREADY_APPLIED")
                elif (form.get("status") == "SKIPPED_NOT_ELIGIBLE"
                      and (form.get("form") or {}).get("pre_submit_blocker")
                      == "APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN"):
                    observed = form["form"]
                    if (observed.get("already_applied") is not False
                        or observed.get("response_impossible") is not True
                        or observed.get("server_resume_count") != observed.get("hidden_server_resume_count")):
                        raise BatchSystemicStop("FORM_INCONSISTENT_WITH_HIDDEN_RESUMES")
                    item.update(
                        status="BLOCKED_ITEM_LOCAL",
                        reason="HH_UI_SELECTOR_UNVERIFIED",
                        initial_state_hidden_count=observed["server_resume_count"],
                        unfinished_unverified_count=observed.get("unfinished_resume_count"),
                        # Per-vacancy initial state was never sufficient to
                        # prove the interactive resume chooser was unavailable.
                        # The applicant can open a separately rendered popup.
                        visibility_setting_inferred=False,
                        moderation_status_inferred=False,
                        user_interface_verified=False,
                        source="HH_FORM_INITIAL_STATE_ONLY",
                    )
                elif form.get("status") != "ELIGIBLE":
                    item.update(status="BLOCKED_ITEM_LOCAL",
                                reason="HH_FORM_UI_UNVERIFIED:"+str(form.get("reason", "")))
                else:
                    title = jd.get("title")
                    observed = (form.get("form") or {}).get("vacancy_title")
                    if not isinstance(title, str) or normalize_target_title(title) != normalize_target_title(str(observed)):
                        raise BatchSystemicStop("FORM_JD_TITLE_DRIFT")
                    # An eligible form is NOT proof of a materialized immutable family.
                    item.update(status="BLOCKED_ITEM_LOCAL",
                                reason="IMMUTABLE_FAMILY_AND_HSTQ_ADAPTER_NOT_VERIFIED")
        except (BatchSystemicStop, BatchItemBlock, ValueError, KeyError, TypeError) as exc:
            # Item-local failures are not promotion to READY.
            if isinstance(exc, BatchItemBlock):
                item.update(status="BLOCKED_ITEM_LOCAL", reason=str(exc))
            else:
                systemic = str(exc)
                item.update(status="STOPPED_SYSTEMIC", reason=systemic)
        items.append(item)
        if systemic:
            break
    return {
        "schema_version": 1, "issue": 137, "run_id": run_id,
        "mode": "PREPARE_ONLY", "status": "STOPPED_SAFE" if systemic else "PARTIAL",
        "scope": list(opps), "items": items,
        "checked": len(items), "hh_live": sum(
            x.get("evidence_status") == "LIVE"
            for x in freshness["rows"] if x.get("opportunity_id") in opps
        ),
        "blocked_hidden": 0,
        "initial_state_hidden_unverified": sum(
            x.get("reason") == "HH_UI_SELECTOR_UNVERIFIED" for x in items
        ),
        "not_live_or_restricted": sum(
            x.get("reason") == "HH_NOT_LIVE_OR_BROWSER_ACCESS_RESTRICTED"
            for x in items),
        "ready": 0, "immutable_hh_reuses": 0,
        "hstq_readback_count": 0, "cover_bound_count": 0,
        "systemic_stop": systemic,
        "application_submits": 0, "applicationlog_appends": 0,
        "hh_resume_writes": 0, "pipeline_hst_writes": 0,
        "q_direct_writes": 0, "master_mutations": 0,
        "evidence_scope": "REAL_HH_LIVE_READ_PLUS_SHEETS_CONNECTOR_SNAPSHOT",
        "not_proven": ["FAMILY_FULL_VISIBLE", "EDITORIAL_REVIEW", "HSTQ_READBACK",
                       "ONE_FROZEN_HH_ID_TWO_LIVE_OPPS"],
    }
