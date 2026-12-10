from __future__ import annotations

import json
import sys
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from hh_retrieval.browser_extension_get_only import launch_dedicated_chrome_get_only

from .editor_get_only_transport import BrowserNativeEditorGetOnlyFetcher
from .hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError
from .hh_curl_inventory_probe import _extract_initial_state
from .hh_strict_resume import (
    ForkTraceability,
    HHStrictResumeError,
    LEGACY_SENT_RESUME_FINGERPRINT,
    full_visible_resume_from_hh_applicant_resume,
    require_cover_binding,
    require_submission_fork,
    validate_fork_traceability,
    verify_canonical_base_mirror,
    verify_vacancy_fork,
)
from .issue130_canonical_identity import (
    CANONICAL_FINGERPRINT,
    Issue130CanonicalIdentityError,
    issue130_state_dir,
    profile_resume_fingerprints,
    resolve_resume_id_by_fingerprint,
)
from .issue130_master_projection import (
    MASTER_REVISION_ID,
    MASTER_V2_HASH,
    load_issue130_master_projection,
)
from .issue130_opp0119_fork import (
    ADAPTATION_SPEC_ID,
    OPPORTUNITY_ID,
    VACANCY_ID,
    build_opp0119_fork_plan,
)
from .issue130_read_only_preflight import ACCEPTED_COVER_REQUIRED, VACANCY_URL

EXACT_VACANCY_TITLE = "Руководитель ит-проектов (реферальная программа)"
FORK_STATE_FILE = "opp0119-fork-state.json"
FORK_PENDING_FILE = "opp0119-fork-copy-pending.json"
FORK_PRIVATE_READBACK_FILE = "opp0119-fork-private-readback.json"


class Issue130Opp0119LiveError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _state_path(name: str) -> Path:
    return issue130_state_dir() / name


def _read_full_visible(fingerprint: str) -> tuple[object, dict[str, object]]:
    resume_id = resolve_resume_id_by_fingerprint(fingerprint)
    with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=45) as fetcher:
        extension_id = launch_dedicated_chrome_get_only()
        fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15)
        fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15)
        capture = fetcher.capture("https://hh.ru/resume/" + resume_id)
    if capture.status_code != 200:
        raise Issue130Opp0119LiveError("ISSUE130_RESUME_READBACK_HTTP_INVALID")
    raw = _extract_initial_state(capture.html)
    state = json.loads(raw) if raw else {}
    applicant_resume = state.get("applicantResume")
    if not isinstance(applicant_resume, dict):
        raise Issue130Opp0119LiveError("ISSUE130_APPLICANT_RESUME_READBACK_MISSING")
    observed = full_visible_resume_from_hh_applicant_resume(
        applicant_resume,
        hh_state=state,
    )
    private_readback = {
        "schema_version": 2,
        "applicantResume": applicant_resume,
        "resumeLanguages": state.get("resumeLanguages"),
    }
    return observed, private_readback


def _verified_canonical() -> tuple[str, dict[str, object]]:
    path = _state_path("canonical-private-readback.json")
    try:
        readback = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Issue130Opp0119LiveError("ISSUE130_CANONICAL_FRESH_READBACK_REQUIRED") from exc

    hh_state: dict[str, object] | None = None
    if isinstance(readback, dict) and isinstance(readback.get("applicantResume"), dict):
        applicant_resume = readback["applicantResume"]
        hh_state = {"resumeLanguages": readback.get("resumeLanguages")}
    else:
        applicant_resume = readback
    if not isinstance(applicant_resume, dict):
        raise Issue130Opp0119LiveError("ISSUE130_CANONICAL_FRESH_READBACK_REQUIRED")

    master = load_issue130_master_projection().resume
    observed = full_visible_resume_from_hh_applicant_resume(
        applicant_resume,
        hh_state=hh_state,
    )
    verification = verify_canonical_base_mirror(
        master,
        observed.resume,
        platform_representation_gaps=observed.platform_representation_gaps,
        platform_derived_fields=observed.platform_derived_fields,
    )
    if not verification.passed:
        raise Issue130Opp0119LiveError(
            "ISSUE130_CANONICAL_BASE_PARITY_BLOCKED:"
            + ",".join(verification.diffs or verification.platform_representation_gaps)
        )
    return verification.full_visible_resume_hash, {
        "full_visible_hash": verification.full_visible_resume_hash,
        "section_hashes": dict(verification.section_hashes),
        "platform_derived_fields": dict(observed.platform_derived_fields),
        "counts": {
            "experience": len(observed.resume.experience),
            "skills": len(observed.resume.skills),
            "education": len(observed.resume.education),
            "courses": len(observed.resume.courses),
            "languages": len(observed.resume.languages),
        },
        "platform_representation_gaps": list(verification.platform_representation_gaps),
    }


def _load_fork_state() -> dict[str, object] | None:
    path = _state_path(FORK_STATE_FILE)
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Issue130Opp0119LiveError("OPP0119_FORK_STATE_INVALID") from exc
    fingerprint = state.get("fork_fingerprint")
    if not isinstance(fingerprint, str):
        raise Issue130Opp0119LiveError("OPP0119_FORK_STATE_INVALID")
    resolve_resume_id_by_fingerprint(fingerprint)
    return state


def _persist_fork_state(fingerprint: str, created_at: str, mode: str) -> dict[str, object]:
    if fingerprint in {CANONICAL_FINGERPRINT, LEGACY_SENT_RESUME_FINGERPRINT}:
        raise Issue130Opp0119LiveError("OPP0119_FORK_IDENTITY_COLLISION")
    resolve_resume_id_by_fingerprint(fingerprint)
    state = {
        "schema_version": 1,
        "opportunity_id": OPPORTUNITY_ID,
        "vacancy_id": VACANCY_ID,
        "fork_fingerprint": fingerprint,
        "canonical_base_fingerprint": CANONICAL_FINGERPRINT,
        "created_at": created_at,
        "identity_mode": mode,
    }
    _state_path(FORK_STATE_FILE).write_text(
        json.dumps(state, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return state


def _recover_pending_fork() -> dict[str, object] | None:
    pending_path = _state_path(FORK_PENDING_FILE)
    if not pending_path.exists():
        return None
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        baseline = set(pending["baseline_fingerprints"])
        created_at = str(pending["created_at"])
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise Issue130Opp0119LiveError("OPP0119_FORK_PENDING_STATE_INVALID") from exc
    current = profile_resume_fingerprints()
    delta = current - baseline
    if len(delta) != 1:
        raise Issue130Opp0119LiveError("OPP0119_FORK_CREATION_AMBIGUOUS_NO_RETRY")
    fingerprint = next(iter(delta))
    state = _persist_fork_state(fingerprint, created_at, "RECOVERED_AFTER_PENDING_COPY")
    pending_path.unlink(missing_ok=True)
    return state


def _create_or_reuse_fork(
    surface: BrowserNativeApplicationSurface,
) -> tuple[dict[str, object], str]:
    existing = _load_fork_state()
    if existing is not None:
        return existing, "REUSED_EXISTING_FORK"

    recovered = _recover_pending_fork()
    if recovered is not None:
        return recovered, "RECOVERED_EXISTING_FORK"

    baseline = profile_resume_fingerprints()
    if CANONICAL_FINGERPRINT not in baseline:
        raise Issue130Opp0119LiveError("OPP0119_CANONICAL_SOURCE_NOT_PRESENT")
    created_at = _utc_now()
    pending_path = _state_path(FORK_PENDING_FILE)
    pending_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "baseline_fingerprints": sorted(baseline),
                "created_at": created_at,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    observation = surface.commit_issue130_opp0119_fork_copy()
    last = profile_resume_fingerprints()
    for _ in range(5):
        delta = last - baseline
        if len(delta) == 1:
            break
        time.sleep(0.8)
        last = profile_resume_fingerprints()
    delta = last - baseline
    if len(delta) != 1:
        raise Issue130Opp0119LiveError("OPP0119_FORK_CREATION_AMBIGUOUS_NO_RETRY")
    fingerprint = next(iter(delta))
    if observation.new_fingerprint is not None and observation.new_fingerprint != fingerprint:
        raise Issue130Opp0119LiveError("OPP0119_FORK_COPY_FINGERPRINT_MISMATCH")
    state = _persist_fork_state(fingerprint, created_at, "CREATED_FROM_VERIFIED_CANONICAL")
    pending_path.unlink(missing_ok=True)
    return state, "CREATED_ONE_FORK"


def run_issue130_opp0119_live() -> dict[str, object]:
    canonical_hash, canonical_summary = _verified_canonical()
    master = load_issue130_master_projection().resume

    with BrowserNativeApplicationSurface(timeout_seconds=45.0) as surface:
        before = surface.inspect_form(url=VACANCY_URL, vacancy_id=VACANCY_ID)
        if before.vacancy_title != EXACT_VACANCY_TITLE:
            raise Issue130Opp0119LiveError("OPP0119_CURRENT_VACANCY_TITLE_DRIFT")
        if before.response_letter_required is not True:
            raise Issue130Opp0119LiveError("OPP0119_COVER_REQUIREMENT_DRIFT")
        if before.already_applied is not False:
            raise Issue130Opp0119LiveError("OPP0119_APPLICATION_STATE_DRIFT")
        if before.response_allowed is not True or before.response_impossible is not False:
            raise Issue130Opp0119LiveError("OPP0119_RESPONSE_STATE_DRIFT")

    plan = build_opp0119_fork_plan(
        exact_current_vacancy_title=before.vacancy_title,
        vacancy_ref="hh:vacancy:137010109:live-inspect",
    )
    with BrowserNativeApplicationSurface(timeout_seconds=45.0) as copy_surface:
        fork_state, creation_mode = _create_or_reuse_fork(copy_surface)
    fork_fingerprint = str(fork_state["fork_fingerprint"])
    fork_id = resolve_resume_id_by_fingerprint(fork_fingerprint)

    prior_fork, _ = _read_full_visible(fork_fingerprint)
    title_summary = {"state": "ALREADY_EXACT_NO_WRITE", "target_fingerprint": fork_fingerprint}
    with BrowserNativeApplicationSurface(timeout_seconds=45.0) as surface:
        if prior_fork.resume.target_title != EXACT_VACANCY_TITLE:
            title_result = surface.write_issue130_opp0119_title(
                url="https://hh.ru/resume/edit/" + fork_id + "/position",
                title=before.vacancy_title,
                target_fingerprint=fork_fingerprint,
            )
            title_summary = title_result.safe_summary()
        after = surface.inspect_form(url=VACANCY_URL, vacancy_id=VACANCY_ID)

    observed, private_readback = _read_full_visible(fork_fingerprint)
    _state_path(FORK_PRIVATE_READBACK_FILE).write_text(
        json.dumps(private_readback, ensure_ascii=False),
        encoding="utf-8",
    )
    verification = verify_vacancy_fork(
        master=master,
        fork=observed.resume,
        current_vacancy_title=EXACT_VACANCY_TITLE,
        platform_representation_gaps=observed.platform_representation_gaps,
        platform_derived_fields=observed.platform_derived_fields,
    )
    if not verification.passed:
        raise Issue130Opp0119LiveError(
            "OPP0119_FORK_FULL_VISIBLE_VERIFICATION_BLOCKED:"
            + ",".join(verification.diffs or verification.platform_representation_gaps)
        )

    if canonical_summary.get("platform_derived_fields", {}).get(
        "shared_contact_routing_hash"
    ) != observed.platform_derived_fields.get("shared_contact_routing_hash"):
        raise Issue130Opp0119LiveError("OPP0119_SHARED_CONTACT_ROUTING_DRIFT")

    read_back_at = _utc_now()
    trace = ForkTraceability(
        opportunity_id=OPPORTUNITY_ID,
        vacancy_id=VACANCY_ID,
        current_vacancy_title=EXACT_VACANCY_TITLE,
        master_revision=MASTER_REVISION_ID,
        master_hash=MASTER_V2_HASH,
        canonical_base_fingerprint=CANONICAL_FINGERPRINT,
        canonical_base_full_visible_hash=canonical_hash,
        adaptation_spec_id=ADAPTATION_SPEC_ID,
        adaptation_spec_hash=plan.adaptation_spec_hash,
        fork_fingerprint=fork_fingerprint,
        full_visible_fork_hash=verification.full_visible_resume_hash,
        created_at=str(fork_state["created_at"]),
        read_back_at=read_back_at,
        status="VERIFIED",
    )
    validate_fork_traceability(
        trace,
        expected_opportunity_id=OPPORTUNITY_ID,
        expected_vacancy_id=VACANCY_ID,
        expected_current_title=EXACT_VACANCY_TITLE,
        expected_master_revision=MASTER_REVISION_ID,
        expected_master_hash=MASTER_V2_HASH,
        expected_canonical_base_fingerprint=CANONICAL_FINGERPRINT,
        expected_canonical_base_full_visible_hash=canonical_hash,
        expected_adaptation_spec_id=ADAPTATION_SPEC_ID,
        expected_adaptation_spec_hash=plan.adaptation_spec_hash,
        expected_fork_full_visible_hash=verification.full_visible_resume_hash,
    )
    require_submission_fork(
        target_fingerprint=fork_fingerprint,
        trace=trace,
        expected_opportunity_id=OPPORTUNITY_ID,
        expected_vacancy_id=VACANCY_ID,
        expected_current_title=EXACT_VACANCY_TITLE,
        canonical_base_fingerprint=CANONICAL_FINGERPRINT,
        expected_full_visible_hash=verification.full_visible_resume_hash,
    )

    complete_refs = {
        "sha256:" + __import__("hashlib").sha256(value.encode()).hexdigest()
        for value in after.server_resume_ids
    }
    if fork_fingerprint not in complete_refs:
        with BrowserNativeApplicationSurface(timeout_seconds=45.0) as completion_surface:
            completion_surface.advance_issue130_verified_draft(
                url="https://hh.ru/profile/resume?resume=" + fork_id,
                inspect_only=False,
                is_fork=True,
            )
        post_completion, _ = _read_full_visible(fork_fingerprint)
        post_verification = verify_vacancy_fork(
            master=master,
            fork=post_completion.resume,
            current_vacancy_title=EXACT_VACANCY_TITLE,
            platform_representation_gaps=post_completion.platform_representation_gaps,
        )
        if (
            not post_verification.passed
            or post_verification.full_visible_resume_hash != verification.full_visible_resume_hash
        ):
            raise Issue130Opp0119LiveError("OPP0119_COMPLETION_CHANGED_PROTECTED_CONTENT")
        with BrowserNativeApplicationSurface(timeout_seconds=45.0) as final_surface:
            after = final_surface.inspect_form(url=VACANCY_URL, vacancy_id=VACANCY_ID)
        complete_refs = {
            "sha256:" + __import__("hashlib").sha256(value.encode()).hexdigest()
            for value in after.server_resume_ids
        }
        if fork_fingerprint not in complete_refs:
            raise Issue130Opp0119LiveError("OPP0119_VERIFIED_FORK_NOT_AVAILABLE_AS_COMPLETE_RESUME")
    if after.vacancy_title != EXACT_VACANCY_TITLE:
        raise Issue130Opp0119LiveError("OPP0119_CURRENT_VACANCY_TITLE_DRIFT")
    if after.response_letter_required is not ACCEPTED_COVER_REQUIRED:
        raise Issue130Opp0119LiveError("OPP0119_COVER_REQUIREMENT_DRIFT")

    if (
        after.already_applied is not False
        or after.response_allowed is not True
        or after.response_impossible is not False
    ):
        raise Issue130Opp0119LiveError("OPP0119_FINAL_APPLICATION_STATE_DRIFT")

    pre_send_blocker = None
    try:
        require_cover_binding(
            accepted_cover_required=True,
            accepted_cover_payload=None,
            hh_cover_control_available=after.cover_control_count == 1,
        )
    except HHStrictResumeError as exc:
        pre_send_blocker = str(exc)
    if pre_send_blocker != "ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE":
        raise Issue130Opp0119LiveError("OPP0119_EXPECTED_COVER_BLOCKER_NOT_PRESERVED")

    report = {
        "schema_version": 1,
        "state": "PASS_ISSUE130_CANONICAL_AND_OPP0119_FORK_VERIFIED",
        "issue": 130,
        "opportunity_id": OPPORTUNITY_ID,
        "vacancy_id": VACANCY_ID,
        "current_vacancy_title": EXACT_VACANCY_TITLE,
        "canonical": canonical_summary,
        "fork": {
            "fingerprint": fork_fingerprint,
            "creation_mode": creation_mode,
            "full_visible_hash": verification.full_visible_resume_hash,
            "section_hashes": dict(verification.section_hashes),
            "adaptation_spec_id": ADAPTATION_SPEC_ID,
            "adaptation_spec_hash": plan.adaptation_spec_hash,
            "counts": {
                "experience": len(observed.resume.experience),
                "skills": len(observed.resume.skills),
                "education": len(observed.resume.education),
                "courses": len(observed.resume.courses),
                "languages": len(observed.resume.languages),
            },
            "protected_field_diffs": list(verification.protected_field_diffs),
            "platform_representation_gaps": list(verification.platform_representation_gaps),
            "title_write": title_summary,
            "platform_derived_fields": dict(observed.platform_derived_fields),
        },
        "pre_send": {
            "state": "BLOCKED_EXPECTED",
            "blocker": pre_send_blocker,
            "cover_required": True,
            "accepted_cover_payload_present": False,
            "application_submission_count": 0,
            "complete_resume_available": True,
            "available_complete_resume_count": len(after.server_resume_ids),
            "already_applied": after.already_applied,
            "response_allowed": after.response_allowed,
        },
        "application_submissions": 0,
        "pipeline_writes": 0,
        "applicationlog_writes": 0,
        "historical_resume_mutations": 0,
    }
    _state_path("opp0119-live-report.json").write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    return report


def main() -> int:
    try:
        if sys.argv[1:] == ["--recover-only"] and os.environ.get("JSOS_ISSUE130_DRAFT_FORK") == "1":
            fork_state = _load_fork_state()
            fork_id = resolve_resume_id_by_fingerprint(str(fork_state["fork_fingerprint"]))
            with BrowserNativeApplicationSurface(timeout_seconds=45) as draft_surface:
                draft_inspect = draft_surface.advance_issue130_verified_draft(
                    url="https://hh.ru/profile/resume?resume=" + fork_id,
                    inspect_only=True,
                    is_fork=True,
                )
            report = draft_inspect.safe_summary()
        elif sys.argv[1:] == ["--recover-only"]:
            pending_path = _state_path(FORK_PENDING_FILE)
            pending = json.loads(pending_path.read_text(encoding="utf-8"))
            current = profile_resume_fingerprints()
            with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=45) as fetcher:
                extension_id = launch_dedicated_chrome_get_only()
                fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15)
                fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15)
                capture = fetcher.capture("https://hh.ru/applicant/profile/me")
            _state_path("profile-private-inspection.html").write_text(
                capture.html, encoding="utf-8"
            )
            if (
                os.environ.get("JSOS_ISSUE130_DRAFT_INSPECT") == "1"
                or os.environ.get("JSOS_ISSUE130_DRAFT_ADVANCE") == "1"
            ):
                canonical_id = resolve_resume_id_by_fingerprint(CANONICAL_FINGERPRINT)
                with BrowserNativeApplicationSurface(timeout_seconds=45) as draft_surface:
                    draft_inspect = draft_surface.advance_issue130_verified_draft(
                        url="https://hh.ru/profile/resume?resume=" + canonical_id,
                        inspect_only=os.environ.get("JSOS_ISSUE130_DRAFT_ADVANCE") != "1",
                    )
                _state_path("canonical-draft-dom-inspection.json").write_text(
                    json.dumps(draft_inspect.safe_summary(), ensure_ascii=False), encoding="utf-8"
                )
                print(json.dumps(draft_inspect.safe_summary(), ensure_ascii=True))
            baseline = set(pending["baseline_fingerprints"])
            report = {
                "state": "FORK_PENDING_INSPECTED",
                "new_count": len(current - baseline),
                "removed_count": len(baseline - current),
                "new_fingerprints": sorted(current - baseline),
                "application_submissions": 0,
            }
            if len(current - baseline) == 1:
                report["recovered"] = _recover_pending_fork()
        else:
            report = run_issue130_opp0119_live()
        code = 0
    except (
        HHApplicationSurfaceError,
        HHStrictResumeError,
        Issue130CanonicalIdentityError,
        Issue130Opp0119LiveError,
        OSError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        error = exc.code if isinstance(exc, HHApplicationSurfaceError) else str(exc)
        report = {
            "schema_version": 1,
            "state": "STOPPED_SAFE",
            "error": error[:600],
            "application_submissions": 0,
            "pipeline_writes": 0,
            "applicationlog_writes": 0,
            "historical_resume_mutations": 0,
        }
        code = 2
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
