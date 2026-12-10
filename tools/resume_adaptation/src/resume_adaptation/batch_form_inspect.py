"""Authenticated HH response-form eligibility pass; never binds or submits."""
from __future__ import annotations
import argparse
import json
import re
import time
from pathlib import Path

from .hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError

_VAC = re.compile(r"^[1-9][0-9]{5,15}$")

def inspect_from_freshness(path: Path, max_candidates: int = 13) -> dict[str, object]:
    source = json.loads(path.read_text(encoding="utf-8"))
    if source.get("stop_reason") or source.get("checks") != len(source.get("rows", [])):
        raise ValueError("FRESHNESS_RECEIPT_INVALID")
    rows = source["rows"]
    if not 1 <= len(rows) <= max_candidates <= 13:
        raise ValueError("FORM_SCOPE_BOUNDS_INVALID")
    seen: set[str] = set()
    results: list[dict[str, object]] = []
    started = time.monotonic()
    stop = None
    for row in rows:
        opp, vacancy = row["opportunity_id"], row["vacancy_id"]
        if opp in seen or not _VAC.fullmatch(vacancy):
            raise ValueError("FORM_SCOPE_IDENTITY_INVALID")
        seen.add(opp)
        if row.get("evidence_status") != "LIVE":
            results.append({"opportunity_id":opp,"vacancy_id":vacancy,
                "status":"SKIPPED_NOT_ELIGIBLE","reason":"NOT_LIVE","seconds":0})
            continue
        began = time.monotonic()
        try:
            with BrowserNativeApplicationSurface(timeout_seconds=45.0) as surface:
                observation = surface.inspect_form(
                    url=f"https://hh.ru/applicant/vacancy_response?vacancyId={vacancy}",
                    vacancy_id=vacancy,
                )
            summary = observation.safe_summary()
            if observation.vacancy_id != vacancy or observation.vacancy_title != row["title"]:
                status, reason = "STOPPED_SYSTEMIC", "CROSS_SOURCE_VACANCY_TITLE_OR_ID_DRIFT"
            elif observation.already_applied is True:
                status, reason = "SKIPPED_ALREADY_SUBMITTED", "HH_ALREADY_APPLIED"
            elif observation.already_applied is None:
                status, reason = "STOPPED_SYSTEMIC", "ALREADY_APPLIED_UNPROVEN"
            elif (getattr(observation, "candidate_resume_ids", ())
                  and getattr(observation, "chooser_observation_state", None) in {
                      "EXPANDED_READ_ONLY", "ALREADY_RENDERED"
                  }):
                # Prefer actual browser-rendered chooser evidence to the
                # inconsistent initial responseImpossible server hint.
                # This is not an exact-id binding or permission to submit.
                status, reason = "ELIGIBLE", "HH_CHOOSER_CANDIDATES_OBSERVED_NOT_BOUND"
            elif observation.response_allowed is not True:
                status, reason = "BLOCKED_ITEM_LOCAL", "HH_ACCESS_FLAG_NOT_UI_PROOF"
            elif observation.response_impossible is not False:
                status, reason = "BLOCKED_ITEM_LOCAL", "HH_INITIAL_STATE_NOT_UI_PROOF"
            else:
                status, reason = "BLOCKED_ITEM_LOCAL", "HH_COLLAPSED_RESUME_CHOOSER_UNINSPECTED"
            results.append({"opportunity_id":opp,"vacancy_id":vacancy,
                "status":status,"reason":reason,"seconds":round(time.monotonic()-began,3),
                "form":summary})
            if status == "STOPPED_SYSTEMIC":
                stop = reason
                break
        except HHApplicationSurfaceError as exc:
            stop = "SYSTEMIC_HH_FORM_SURFACE:" + exc.code
            results.append({"opportunity_id":opp,"vacancy_id":vacancy,
                "status":"STOPPED_SYSTEMIC","reason":stop,
                "seconds":round(time.monotonic()-began,3)})
            break
    return {"schema_version":1,"source_receipt":str(path),"checks":len(results),
        "elapsed_seconds":round(time.monotonic()-started,3),"stop_reason":stop,
        "rows":results,"application_submits":0,"applicationlog_appends":0,"pipeline_writes":0}

def main() -> int:
    parser=argparse.ArgumentParser(description="Authenticated HH form inspection for bounded batch")
    parser.add_argument("--freshness-receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args=parser.parse_args()
    try:
        result=inspect_from_freshness(args.freshness_receipt)
    except (ValueError,OSError,json.JSONDecodeError) as exc:
        print(json.dumps({"state":"STOPPED_SAFE","error":str(exc)},ensure_ascii=True))
        return 2
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k!="rows"},ensure_ascii=True))
    for row in result["rows"]:
        print(json.dumps({k:v for k,v in row.items() if k!="form"},ensure_ascii=True))
    return 2 if result["stop_reason"] else 0

if __name__=="__main__":
    raise SystemExit(main())
