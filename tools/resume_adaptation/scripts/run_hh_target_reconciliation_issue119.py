from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
from pathlib import Path
from typing import Any

from hh_retrieval.browser_extension_get_only import launch_dedicated_chrome_get_only
from resume_adaptation.editor_get_only_transport import BrowserNativeEditorGetOnlyFetcher
from resume_adaptation.hashing import stable_hash
from resume_adaptation.hh_curl_inventory_probe import _discover_resume_ids, _extract_initial_state
from resume_adaptation.hh_target_reconciliation import (
    BrowserNativeIssue119Writer,
    COURSES_REMOVE,
    HISTORICAL_E2E_EXCLUDED_SHA256,
    HHReconciliationError,
    SKILLS_ADDED,
    TARGET_RESUME_ID_SHA256,
    TARGET_STATE_BEFORE,
    TARGET_TITLE,
    build_mutation_plan,
    classify_reconciliation_state,
    launch_dedicated_chrome_issue119,
    protected_projection,
    validate_authorized_derived_skill_delta,
    validate_plan,
    validate_postwrite_resume,
    validate_prewrite_resume,
)

INVENTORY_URL = "https://hh.ru/applicant/profile/me"
TARGET_FP = "sha256:" + TARGET_RESUME_ID_SHA256
VISIBILITY_TEXT = "Видно всем работодателям, зарегистрированным на hh.ru"


def _capture(fetcher: BrowserNativeEditorGetOnlyFetcher, url: str) -> str:
    capture = fetcher.capture(url)
    if capture.status_code != 200:
        raise HHReconciliationError(f"I119_HTTP_STATUS_{capture.status_code}")
    if capture.final_url.rstrip("/") != url.rstrip("/"):
        raise HHReconciliationError("I119_CAPTURE_ROUTE_MISMATCH")
    lowered = capture.html.casefold()
    if any(
        marker in lowered
        for marker in (
            "captcha_key",
            "captchasid",
            "подтвердите, что вы не робот",
            "проверка не пройдена",
        )
    ):
        raise HHReconciliationError("I119_SESSION_CHALLENGE")
    return capture.html


def _resume_from_detail(html: str) -> dict[str, Any]:
    raw = _extract_initial_state(html)
    if raw is None:
        raise HHReconciliationError("I119_INITIAL_STATE_MISSING")
    state = json.loads(raw)
    resume = state.get("applicantResume")
    if not isinstance(resume, dict):
        raise HHReconciliationError("I119_APPLICANT_RESUME_MISSING")
    return resume


def _fresh_target(
    fetcher: BrowserNativeEditorGetOnlyFetcher,
) -> tuple[str, dict[str, Any], str, tuple[str, ...]]:
    inventory_html = _capture(fetcher, INVENTORY_URL)
    ids = _discover_resume_ids(inventory_html, expected_host="hh.ru")
    target = [
        rid for rid in ids if hashlib.sha256(rid.encode()).hexdigest() == TARGET_RESUME_ID_SHA256
    ]
    excluded = [
        rid
        for rid in ids
        if hashlib.sha256(rid.encode()).hexdigest() == HISTORICAL_E2E_EXCLUDED_SHA256
    ]
    if len(target) != 1:
        raise HHReconciliationError("I119_TARGET_NOT_UNIQUE")
    if len(excluded) != 1:
        raise HHReconciliationError("I119_EXCLUDED_IDENTITY_DRIFT")
    rid = target[0]
    detail_html = _capture(fetcher, "https://hh.ru/resume/" + rid)
    return rid, _resume_from_detail(detail_html), detail_html, ids


def _safe_hash(value: object) -> str:
    return "sha256:" + stable_hash(value)


def _write_private(root: Path, name: str, value: object) -> None:
    (root / name).write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


def _read_private(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _embedded_json_values(html: str, key: str) -> list[object]:
    decoded = html_lib.unescape(html)
    needle = json.dumps(key) + ":"
    values: list[object] = []
    start = 0
    decoder = json.JSONDecoder()
    while True:
        index = decoded.find(needle, start)
        if index < 0:
            break
        try:
            value, _end = decoder.raw_decode(decoded[index + len(needle) :])
            values.append(value)
        except json.JSONDecodeError:
            pass
        start = index + len(needle)
    return values


def _course_membership_fingerprints(html: str, *, course_id: int) -> tuple[str, ...]:
    observed: set[tuple[str, ...]] = set()
    for value in _embedded_json_values(html, "additionalEducation"):
        if not isinstance(value, list):
            continue
        for row in value:
            if not isinstance(row, dict) or row.get("id") != course_id:
                continue
            resumes = row.get("resumes")
            if not isinstance(resumes, list):
                raise HHReconciliationError("I119_COURSE_MEMBERSHIP_MISSING")
            fingerprints: list[str] = []
            for membership in resumes:
                if not isinstance(membership, dict) or not isinstance(membership.get("hash"), str):
                    raise HHReconciliationError("I119_COURSE_MEMBERSHIP_INVALID")
                fingerprints.append(
                    "sha256:"
                    + hashlib.sha256(membership["hash"].encode("utf-8")).hexdigest()
                )
            observed.add(tuple(sorted(fingerprints)))
    if len(observed) != 1:
        raise HHReconciliationError("I119_COURSE_MEMBERSHIP_AMBIGUOUS")
    return next(iter(observed))


def _profile_resume_target_binding(html: str) -> tuple[str, int]:
    observed: set[tuple[str, int]] = set()
    for value in _embedded_json_values(html, "profileResumes"):
        if not isinstance(value, list):
            continue
        rows: list[tuple[str, str | None]] = []
        for item in value:
            if not isinstance(item, dict) or not isinstance(item.get("resumeHash"), str):
                continue
            fields = item.get("fields")
            title: str | None = None
            if isinstance(fields, dict):
                raw_title = fields.get("title")
                if (
                    isinstance(raw_title, list)
                    and len(raw_title) == 1
                    and isinstance(raw_title[0], dict)
                    and isinstance(raw_title[0].get("string"), str)
                ):
                    title = raw_title[0]["string"]
            fp = "sha256:" + hashlib.sha256(item["resumeHash"].encode("utf-8")).hexdigest()
            rows.append((fp, title))
        matches = [fp for fp, title in rows if title == TARGET_TITLE]
        if matches:
            if len(matches) != 1:
                raise HHReconciliationError("I119_TARGET_TITLE_NOT_UNIQUE_IN_PROFILE_RESUMES")
            observed.add((matches[0], len(rows)))
    if len(observed) != 1:
        raise HHReconciliationError("I119_PROFILE_RESUME_BINDING_AMBIGUOUS")
    return next(iter(observed))


def _course_id_map(resume: dict[str, Any]) -> dict[tuple[object, object, object], int]:
    rows = resume.get("additionalEducation")
    if not isinstance(rows, list):
        raise HHReconciliationError("I119_COURSES_MISSING")
    output: dict[tuple[object, object, object], int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = (row.get("name"), row.get("organization"), row.get("year"))
        item_id = row.get("id")
        if key in COURSES_REMOVE:
            if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 1:
                raise HHReconciliationError("I119_COURSE_ID_INVALID")
            output[key] = item_id
    return output


def _prior_attempt_ledger(root: Path) -> dict[str, object]:
    path = root / "reconciliation_result.json"
    if not path.exists():
        return {"prior_command_attempt_count": 0, "prior_issued_actions": []}
    try:
        value = _read_private(path)
    except (OSError, json.JSONDecodeError):
        return {"prior_command_attempt_count": 0, "prior_issued_actions": []}
    if not isinstance(value, dict):
        return {"prior_command_attempt_count": 0, "prior_issued_actions": []}
    return {
        "prior_command_attempt_count": int(value.get("hh_mutation_count", 0) or 0),
        "prior_issued_actions": value.get("issued_actions", []),
        "prior_state": value.get("state"),
        "prior_error": value.get("error"),
    }


def main() -> int:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise HHReconciliationError("I119_LOCALAPPDATA_REQUIRED")
    root = Path(local) / "JobSearchOS" / "hh_application" / "issue119"
    root.mkdir(parents=True, exist_ok=True)

    prior_ledger = _prior_attempt_ledger(root)
    issued: list[str] = []
    command_attempt_count = 0
    try:
        with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=45.0) as fetcher:
            extension_id = launch_dedicated_chrome_get_only()
            fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15.0)
            fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15.0)
            rid, current, detail_html, inventory_ids = _fresh_target(fetcher)
            current_state = classify_reconciliation_state(current)
            inventory_fps = tuple(
                sorted(
                    "sha256:" + hashlib.sha256(item.encode("utf-8")).hexdigest()
                    for item in inventory_ids
                )
            )

            baseline_path = root / "prewrite_applicant_resume_live.json"
            if baseline_path.exists():
                baseline = _read_private(baseline_path)
                if not isinstance(baseline, dict):
                    raise HHReconciliationError("I119_PREWRITE_BASELINE_INVALID")
                validate_prewrite_resume(baseline)
            else:
                if current_state != TARGET_STATE_BEFORE:
                    raise HHReconciliationError("I119_PREWRITE_BASELINE_MISSING_FOR_PARTIAL_STATE")
                baseline = current
                _write_private(root, "prewrite_applicant_resume_live.json", baseline)

            plan = build_mutation_plan(rid, current)
            validate_plan(plan)
            protected_baseline = protected_projection(baseline)
            original_course_ids = _course_id_map(baseline)

            pre_membership: dict[str, list[str]] = {}
            for command in plan:
                editor_html = _capture(fetcher, command.url)
                if command.action == "reconcile_skills":
                    old_chip = 'data-qa="chips-trigger-chip-системные интеграции"'
                    if old_chip not in editor_html:
                        raise HHReconciliationError("I119_SKILL_EDITOR_OLD_VALUE_MISSING")
                    if any(
                        f'data-qa="chips-trigger-chip-{value}"' in editor_html
                        for value in SKILLS_ADDED
                    ):
                        raise HHReconciliationError("I119_SKILL_EDITOR_NEW_VALUE_PREEXISTS")
                    continue

                if command.action != "detach_course_target" or command.expected is None:
                    raise HHReconciliationError("I119_PLAN_ACTION_INVALID")
                for value in command.expected.values():
                    if value not in editor_html:
                        raise HHReconciliationError("I119_COURSE_EDITOR_PRECONDITION_MISMATCH")
                target_binding, _profile_count = _profile_resume_target_binding(editor_html)
                if target_binding != TARGET_FP:
                    raise HHReconciliationError("I119_COURSE_EDITOR_TARGET_BINDING_MISMATCH")
                item_id = int(command.url.split("/additionalEducation/", 1)[1].split("?", 1)[0])
                membership = _course_membership_fingerprints(editor_html, course_id=item_id)
                if membership != inventory_fps:
                    raise HHReconciliationError("I119_COURSE_MEMBERSHIP_PRECONDITION_MISMATCH")
                pre_membership[command.expected["name"]] = list(membership)

        run_start = {
            "state": "PREWRITE_PASS",
            "current_reconciliation_state": current_state,
            "target_fingerprint": TARGET_FP,
            "inventory_count": len(inventory_ids),
            "protected_baseline_sha256": _safe_hash(protected_baseline),
            "current_access_type": current.get("accessType"),
            "detail_visibility_text_present": VISIBILITY_TEXT in detail_html,
            "plan": [
                {
                    "action": command.action,
                    "target_class": (
                        "TARGET_KEYSKILLS"
                        if command.action == "reconcile_skills"
                        else "TARGET_ADDITIONAL_EDUCATION_MEMBERSHIP"
                    ),
                    "expected": command.expected,
                }
                for command in plan
            ],
            "course_membership_before": pre_membership,
            **prior_ledger,
        }
        _write_private(root, "resume_run_start.json", current)
        _write_private(root, "prewrite_execution_summary.json", run_start)

        if plan:
            with BrowserNativeIssue119Writer(timeout_seconds=45.0) as writer:
                extension_id = launch_dedicated_chrome_issue119()
                writer.coordinator.wait_ready(extension_id, timeout_seconds=15.0)
                for command in plan:
                    writer.mutate(command)
                    issued.append(command.action)
                    command_attempt_count += 1

        with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=45.0) as fetcher:
            extension_id = launch_dedicated_chrome_get_only()
            fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15.0)
            fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15.0)
            post_rid, post, post_detail_html, post_inventory_ids = _fresh_target(fetcher)

            if post_rid != rid:
                raise HHReconciliationError("I119_POSTWRITE_TARGET_IDENTITY_MISMATCH")
            post_inventory_fps = tuple(
                sorted(
                    "sha256:" + hashlib.sha256(item.encode("utf-8")).hexdigest()
                    for item in post_inventory_ids
                )
            )
            if post_inventory_fps != inventory_fps:
                raise HHReconciliationError("I119_POSTWRITE_INVENTORY_IDENTITY_DRIFT")

            validate_postwrite_resume(post, protected_before=protected_baseline)
            validate_authorized_derived_skill_delta(baseline, post, skills_mutated=True)

            expected_other_members = tuple(fp for fp in inventory_fps if fp != TARGET_FP)
            membership_after: dict[str, list[str]] = {}
            for key in COURSES_REMOVE:
                item_id = original_course_ids.get(key)
                if item_id is None:
                    raise HHReconciliationError("I119_ORIGINAL_COURSE_ID_MISSING")
                url = (
                    f"https://hh.ru/profile/edit/additionalEducation/{item_id}"
                    f"?resumeFrom={rid}"
                )
                editor_html = _capture(fetcher, url)
                target_binding, _profile_count = _profile_resume_target_binding(editor_html)
                if target_binding != TARGET_FP:
                    raise HHReconciliationError("I119_POSTWRITE_COURSE_TARGET_BINDING_MISMATCH")
                membership = _course_membership_fingerprints(editor_html, course_id=item_id)
                if membership != expected_other_members:
                    raise HHReconciliationError("I119_POSTWRITE_COURSE_MEMBERSHIP_MISMATCH")
                membership_after[str(key[0])] = list(membership)

        post_summary = {
            "state": "PASS",
            "target_fingerprint": TARGET_FP,
            "target_title": TARGET_TITLE,
            "protected_projection_sha256": _safe_hash(protected_projection(post)),
            "protected_equal_to_original": protected_projection(post) == protected_baseline,
            "derived_skill_delta_exact": True,
            "access_type": post.get("accessType"),
            "detail_visibility_text_present": VISIBILITY_TEXT in post_detail_html,
            "command_attempt_count_this_run": command_attempt_count,
            "issued_actions_this_run": issued,
            "prior_attempt_ledger": prior_ledger,
            "confirmed_effective_target_mutations": 3,
            "skills_added": list(SKILLS_ADDED),
            "skills_replaced": {
                "before": "системные интеграции",
                "after": "принципы системных интеграций",
            },
            "courses_detached_from_target": [
                {"name": name, "organization": organization, "year": year}
                for name, organization, year in COURSES_REMOVE
            ],
            "course_membership_after": membership_after,
            "other_hh_resume_profile_mutations": 0,
            "visibility_access_mutations": 0,
            "master_mutations": 0,
        }
        _write_private(root, "postwrite_applicant_resume_live.json", post)
        _write_private(root, "reconciliation_result.json", post_summary)
        print(json.dumps(post_summary, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        code = exc.code if isinstance(exc, HHReconciliationError) else type(exc).__name__
        stopped = {
            "state": "STOPPED_SAFE",
            "error": code,
            "command_attempt_count_this_run": command_attempt_count,
            "issued_actions_this_run": issued,
            "prior_attempt_ledger": prior_ledger,
            "other_hh_resume_profile_mutations": 0,
            "visibility_access_mutations": 0,
            "master_mutations": 0,
        }
        _write_private(root, "reconciliation_result.json", stopped)
        print(json.dumps(stopped, ensure_ascii=False, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
