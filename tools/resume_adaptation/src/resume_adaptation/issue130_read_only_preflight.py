from __future__ import annotations

import json

from .hh_application_surface import (
    BrowserNativeApplicationSurface,
    HHApplicationSurfaceError,
    ResumeCreateNavigationResult,
)
from .hh_strict_resume import full_visible_resume_hash
from .issue130_opp0119_fork import build_opp0119_fork_plan

OPPORTUNITY_ID = "OPP-0119"
VACANCY_ID = "137010109"
VACANCY_URL = "https://hh.ru/applicant/vacancy_response?vacancyId=" + VACANCY_ID
ACCEPTED_COVER_REQUIRED = True


def run_issue130_read_only_preflight() -> dict[str, object]:
    with BrowserNativeApplicationSurface(timeout_seconds=45.0) as surface:
        inspection = surface.inspect_form(url=VACANCY_URL, vacancy_id=VACANCY_ID)
        try:
            create_result = surface.inspect_resume_create()
            if isinstance(create_result, ResumeCreateNavigationResult):
                create_surface = {
                    "schema_version": 2,
                    "contract_ref": "hh-resume-create-tab-inspect-v2",
                    "transport": "USER_LOCAL_CHROMIUM_EXTENSION_TAB_READ_ONLY",
                    **create_result.safe_summary(),
                    "state": "STOPPED_SAFE",
                    "error": "APP_RESUME_CREATE_NAVIGATION_DRIFT",
                    "hh_mutation_count": 0,
                    "application_submission_count": 0,
                }
            else:
                create_surface = {
                    "schema_version": 2,
                    "contract_ref": "hh-resume-create-tab-inspect-v2",
                    "transport": "USER_LOCAL_CHROMIUM_EXTENSION_TAB_READ_ONLY",
                    **create_result.safe_summary(),
                    "state": "PASS",
                    "inspection_state": create_result.state,
                    "hh_mutation_count": 0,
                    "application_submission_count": 0,
                }
        except HHApplicationSurfaceError as exc:
            create_surface = {
                "schema_version": 2,
                "state": "STOPPED_SAFE",
                "contract_ref": "hh-resume-create-tab-inspect-v2",
                "transport": "USER_LOCAL_CHROMIUM_EXTENSION_TAB_READ_ONLY",
                "error": exc.code,
                "hh_mutation_count": 0,
                "application_submission_count": 0,
            }

    vacancy_title = inspection.vacancy_title
    if vacancy_title is None or not vacancy_title.strip():
        raise HHApplicationSurfaceError("APP_VACANCY_TITLE_UNPROVEN")

    fork_plan = build_opp0119_fork_plan(
        exact_current_vacancy_title=vacancy_title,
        vacancy_ref=f"hh:vacancy:{VACANCY_ID}:application-inspect",
    )

    blockers: list[str] = []
    if create_surface.get("state") != "PASS":
        create_error = create_surface.get("error")
        blockers.append(
            str(create_error)
            if isinstance(create_error, str) and create_error
            else "HH_CREATE_SURFACE_UNPROVEN"
        )
    if inspection.pre_submit_blocker is not None:
        blockers.append(inspection.pre_submit_blocker)
    if inspection.response_allowed is not True:
        blockers.append("APP_RESPONSE_NOT_ALLOWED")
    if inspection.response_impossible is True:
        blockers.append("APP_RESPONSE_IMPOSSIBLE")

    if ACCEPTED_COVER_REQUIRED:
        if inspection.cover_control_count != 1:
            blockers.append("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
        else:
            blockers.append("ITEM_BLOCKED_REQUIRED_COVER_MISSING")

    return {
        "schema_version": 1,
        "state": (
            "PASS_READ_ONLY_PREFLIGHT"
            if not blockers
            else "READ_ONLY_PREFLIGHT_COMPLETE_WITH_BLOCKERS"
        ),
        "issue": 130,
        "opportunity_id": OPPORTUNITY_ID,
        "vacancy_id": VACANCY_ID,
        "exact_current_vacancy_title": vacancy_title,
        "application_inspect": inspection.safe_summary(),
        "fork_surface": {
            "schema_version": 2,
            "state": create_surface.get("state"),
            "contract_ref": "hh-resume-fork-surface-evidence-v2",
            "transport": create_surface.get("transport"),
            "create_route": create_surface.get("route"),
            "hh_mutation_count": 0,
            "application_submission_count": 0,
        },
        "create_surface": create_surface,
        "accepted_cover_required": ACCEPTED_COVER_REQUIRED,
        "expected_fork": {
            "target_title": fork_plan.fork.target_title,
            "full_visible_hash": full_visible_resume_hash(fork_plan.fork),
            "adaptation_spec_id": fork_plan.adaptation_spec_id,
            "adaptation_spec_hash": fork_plan.adaptation_spec_hash,
            "operations": list(fork_plan.operations),
            "master_fact_ref_count": len(fork_plan.master_fact_refs),
            "master_traceability_state": fork_plan.verification.state,
        },
        "dry_blockers": blockers,
        "hh_mutation_count": 0,
        "resume_bind_count": 0,
        "application_submission_count": 0,
        "pipeline_write_count": 0,
        "applicationlog_write_count": 0,
    }


def main() -> int:
    try:
        result = run_issue130_read_only_preflight()
    except Exception as exc:
        if isinstance(
            exc,
            (
                HHApplicationSurfaceError,
            ),
        ):
            code = exc.code
        else:
            code = "ISSUE130_READ_ONLY_PREFLIGHT_UNEXPECTED"
        result = {
            "schema_version": 1,
            "state": "STOPPED_SAFE",
            "issue": 130,
            "opportunity_id": OPPORTUNITY_ID,
            "vacancy_id": VACANCY_ID,
            "error": code,
            "hh_mutation_count": 0,
            "resume_bind_count": 0,
            "application_submission_count": 0,
            "pipeline_write_count": 0,
            "applicationlog_write_count": 0,
        }
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 2

    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
