"""Single newly authorized HH send after SUB-0022 was consumed without a click.

No prior intent, claim, or receipt is ever changed. A fresh, independently
authenticated HH negative state must precede a NEW one-shot SUB-0023 attempt.
The live console gives a new user decision; no CLI flag grants send authority.
The existing native Phase15 Chrome extension remains the ONLY HH transport.

Sheets writes intentionally remain the connected port owner's responsibility.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobsync_quality.full_visible_submission_snapshot import FullVisibleSubmissionSnapshotStore

from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError
from .semantic_authorized_submit import ApprovedTarget, P7Stop, SendAuthority
from .semantic_p7_native_hh import NativeP7HH
from . import semantic_p7_local_single_send as single

_NEW_SUBMISSION = "SUB-0023"
_CONFIRM = "SEND OPP-0064 SUB-0023"
_RECEIPT_NAME = "OPP-0064-SUB-0023-single-send-result.json"
_OLD_RECEIPT_NAME = "OPP-0064-single-send-result.json"
_PRECLAIM_ARCHIVE = "OPP-0064-SUB-0023-preclaim-bind-failure-preserved.json"
_PRECLAIM_SNAPSHOT = ("resume-snapshot:v2:OPP-0064:"
    "RSNAP2-3c6f2938640e7303276cc63312d1a84e033153814d40aee31c92d8cf31851426:"
    "sha256:342488429956e5b6412831022ef5a66e591ace3ab18673eed2c4fe46faa47049")


def _read_json(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
        raise RuntimeError("RECONCILED_HISTORY_MISSING_OR_UNSAFE")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("RECONCILED_HISTORY_UNREADABLE") from exc
    if not isinstance(value, dict):
        raise RuntimeError("RECONCILED_HISTORY_INVALID")
    return value


def _old_consumed_proof(root: Path) -> None:
    """Only these exact immutable old post-intent assets may permit a new ID."""
    receipt = _read_json(root / _OLD_RECEIPT_NAME)
    intent = _read_json(root / single._OPP / "dispatch-intent.json")
    claim = _read_json(root / "submission-claims" / "SUB-0022.json")
    for item in (receipt, intent, claim):
        if (item.get("opportunity_id") != single._OPP
            or item.get("vacancy_id") != single._VACANCY
            or item.get("submission_id") != "SUB-0022"):
            raise RuntimeError("PRIOR_EXACT_TARGET_MISMATCH")
    if (receipt.get("status") != "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY"
        or receipt.get("error_code") != "HHApplicationSurfaceError"
        or receipt.get("hh_error_code") != "APP_POPUP_MODAL_NOT_UNIQUE"
        or receipt.get("failure_stage") != "INTENT_DURABLE"
        or receipt.get("snapshot_reference") != single._SNAPSHOT_REFERENCE
        or receipt.get("hh_reconciliation")
        or receipt.get("dispatch_attempted")
        or intent != claim
        or intent.get("snapshot_reference") != single._SNAPSHOT_REFERENCE
        or intent.get("hh_resume_fingerprint") != single._FINGERPRINT
        or intent.get("cover_sha256") != single._COVER_SHA
        or intent.get("irreversible_dispatch_or_unknown_after_crash") is not True):
        raise RuntimeError("PRIOR_CONSUMED_INTENT_EVIDENCE_MISMATCH")
    snapshot = FullVisibleSubmissionSnapshotStore(root / "snapshots-v2").resolve(
        single._SNAPSHOT_REFERENCE,
        expected_opportunity_id=single._OPP, expected_submission_id="SUB-0022",
    )
    if (snapshot.vacancy_id != single._VACANCY
        or snapshot.source_fork_fingerprint != single._FINGERPRINT
        or snapshot.full_visible_hash != single._FULL_VISIBLE_HASH):
        raise RuntimeError("PRIOR_CONSUMED_SNAPSHOT_MISMATCH")


def _new_attempt_paths(root: Path) -> tuple[Path, Path, Path]:
    attempt_root = root / "attempts" / _NEW_SUBMISSION
    receipt = root / _RECEIPT_NAME
    global_claim = root / "submission-claims" / f"{_NEW_SUBMISSION}.json"
    # No prior attempt may be erased or renamed to bypass exclusivity.
    for path in (
        root, root / "attempts", attempt_root,
        root / "submission-claims", receipt, global_claim, root / "snapshots-v2",
    ):
        if path.is_symlink():
            raise RuntimeError("NEW_ATTEMPT_SYMLINK_FORBIDDEN")
    if receipt.exists() or attempt_root.exists() or global_claim.exists():
        raise RuntimeError("NEW_ATTEMPT_ALREADY_EXISTS_NO_RETRY")
    return attempt_root, receipt, global_claim


def _prove_preclaim_binding_failure(root: Path) -> tuple[Path, Path]:
    """Prove SUB-0023 failed before any durable claim. Never clear old state."""
    original = root / _RECEIPT_NAME
    archive = root / _PRECLAIM_ARCHIVE
    claim = root / "submission-claims" / f"{_NEW_SUBMISSION}.json"
    attempt = root / "attempts" / _NEW_SUBMISSION
    for p in (root, original, archive, claim, attempt, root / "snapshots-v2"):
        if p.is_symlink():
            raise RuntimeError("PRECLAIM_RECOVERY_SYMLINK_REFUSED")
    if archive.exists() or claim.exists() or attempt.exists():
        raise RuntimeError("PRECLAIM_RECOVERY_CONSUMED_OR_DURABLE_STATE")
    prior = _read_json(original)
    if (prior.get("opportunity_id") != single._OPP
        or prior.get("vacancy_id") != single._VACANCY
        or prior.get("submission_id") != _NEW_SUBMISSION
        or prior.get("previous_consumed_submission") != "SUB-0022"
        or prior.get("status") != "STOPPED_BEFORE_SEND"
        or prior.get("failure_stage") != "NATIVE_BIND"
        or prior.get("error_class") != "HHApplicationSurfaceError"
        or prior.get("hh_error_code") != "APP_RESUME_INCONSISTENCIES_PRESENT"
        or prior.get("hh_reconciliation")
        or prior.get("dispatch_attempted")
        or prior.get("sheet_persistence") !=
            "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"
        or prior.get("snapshot_reference") != _PRECLAIM_SNAPSHOT):
        raise RuntimeError("PRECLAIM_RECOVERY_PRIOR_RECEIPT_NOT_PROVEN")
    frozen = FullVisibleSubmissionSnapshotStore(root / "snapshots-v2").resolve(
        _PRECLAIM_SNAPSHOT, expected_opportunity_id=single._OPP,
        expected_submission_id=_NEW_SUBMISSION,
    )
    if (frozen.vacancy_id != single._VACANCY
        or frozen.source_fork_fingerprint != single._FINGERPRINT
        or frozen.full_visible_hash != single._FULL_VISIBLE_HASH):
        raise RuntimeError("PRECLAIM_RECOVERY_FROZEN_SNAPSHOT_DRIFT")
    return original, archive


def _hh_negative_now(installed_root: Path) -> str:
    """Fresh authenticated HH server observation, not a user-supplied JSON flag."""
    with temporary_exact_extension(installed_root):
        with BrowserNativeApplicationSurface(
            timeout_seconds=45,
            accepted_target_fingerprint=single._FINGERPRINT,
        ) as browser:
            observed = browser.inspect_form(
                url=f"https://hh.ru/applicant/vacancy_response?vacancyId={single._VACANCY}",
                vacancy_id=single._VACANCY,
            )
    if (observed.vacancy_id != single._VACANCY
        or observed.vacancy_title != single._TITLE
        or observed.already_applied is not False
        or bool(observed.used_server_resume_ids)
        or observed.response_allowed is not True
        or observed.response_impossible is not False
        or observed.resume_inconsistency_count != 0
        or single._RESUME_ID not in observed.server_resume_ids
        or single._RESUME_ID in observed.hidden_server_resume_ids):
        raise RuntimeError("CURRENT_AUTHENTICATED_HH_NEGATIVE_OR_TARGET_UNPROVEN")
    return datetime.now(timezone.utc).isoformat()


def _claim_new_submission(global_claim: Path, reference: str) -> None:
    """Globally consumes SUB-0023 before local durable intent; never undo it."""
    data = json.dumps({
        "schema_version": 1, "opportunity_id": single._OPP,
        "vacancy_id": single._VACANCY, "submission_id": _NEW_SUBMISSION,
        "snapshot_reference": reference, "previous_consumed_submission": "SUB-0022",
        "irreversible_dispatch_or_unknown_after_crash": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }, ensure_ascii=False, sort_keys=True).encode("utf-8")
    global_claim.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(global_claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _diagnose_failed_bind_without_submit(
    installed_root: Path, root: Path, cover: str,
) -> int:
    """Exact popup binding diagnostic after proven pre-claim failure; no send."""
    receipt = _read_json(root / _RECEIPT_NAME)
    if (receipt.get("opportunity_id") != single._OPP
        or receipt.get("vacancy_id") != single._VACANCY
        or receipt.get("submission_id") != _NEW_SUBMISSION
        or receipt.get("previous_consumed_submission") != "SUB-0022"
        or receipt.get("sheet_persistence") != "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"
        or receipt.get("status") != "STOPPED_BEFORE_SEND"
        or receipt.get("failure_stage") != "NATIVE_BIND"
        or receipt.get("error_class") != "HHApplicationSurfaceError"
        or receipt.get("hh_error_code") != "APP_RESUME_INCONSISTENCIES_PRESENT"
        or receipt.get("hh_reconciliation")
        or receipt.get("dispatch_attempted")
        or not isinstance(receipt.get("snapshot_reference"), str)):
        raise RuntimeError("DIAGNOSTIC_REQUIRES_EXACT_PRESEND_RESUME_INCONSISTENCY_RECEIPT")
    claim = root / "submission-claims" / f"{_NEW_SUBMISSION}.json"
    attempted = root / "attempts" / _NEW_SUBMISSION
    diagnostic_parent = root / "diagnostics"
    diagnostic_root = diagnostic_parent / _NEW_SUBMISSION
    if (claim.exists() or claim.is_symlink() or attempted.exists()
        or attempted.is_symlink() or diagnostic_parent.is_symlink()
        or diagnostic_root.is_symlink()):
        raise RuntimeError("DIAGNOSTIC_NEW_SUB_ALREADY_CLAIMED_OR_ATTEMPTED")
    resolved = FullVisibleSubmissionSnapshotStore(root / "snapshots-v2").resolve(
        receipt["snapshot_reference"],
        expected_opportunity_id=single._OPP,
        expected_submission_id=_NEW_SUBMISSION,
    )
    if (resolved.full_visible_hash != single._FULL_VISIBLE_HASH
        or resolved.source_fork_fingerprint != single._FINGERPRINT
        or resolved.vacancy_id != single._VACANCY):
        raise RuntimeError("DIAGNOSTIC_NEW_SNAPSHOT_DRIFT")
    target = ApprovedTarget(single._OPP, single._VACANCY, single._COMPANY, single._TITLE)
    response: dict[str, object] = {
        "mode": "EXACT_HH_POPUP_BIND_NO_SUBMIT",
        "opportunity_id": single._OPP, "vacancy_id": single._VACANCY,
        "submission_id": _NEW_SUBMISSION,
        "application_submits": 0, "applicationlog_appends": 0,
        "pipeline_writes": 0, "status": "BLOCKED_NO_SEND",
    }
    try:
        # A separate diagnostic-only root is never given send authority
        # and never alters the original claim, intent, or receipt.
        with NativeP7HH(installed_root, diagnostic_root) as native:
            proof = native.bind_exact(
                target, hh_resume_id=single._RESUME_ID,
                submission_id=_NEW_SUBMISSION, cover=cover,
                expected_resume_title=single._FAMILY_TITLE,
            )
            if (proof.hh_resume_id != single._RESUME_ID
                or proof.family_fingerprint != single._FINGERPRINT
                or proof.cover_sha256 != single._COVER_SHA
                or proof.state != "TARGET_BOUND_EXACT"
                or proof.cover_state != "BOUND_EXACT"
                or proof.submit_controls != 1):
                raise P7Stop("DIAGNOSTIC_EXACT_TARGET_BINDING_UNPROVEN")
            response["status"] = "EXACT_TARGET_BINDING_CONFIRMED_NO_SEND"
    except (HHApplicationSurfaceError, P7Stop) as exc:
        response["error_code"] = exc.code if isinstance(exc, HHApplicationSurfaceError) else str(exc)
    response["observed_at"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(response, ensure_ascii=False, indent=2), flush=True)
    return 0 if response["status"] == "EXACT_TARGET_BINDING_CONFIRMED_NO_SEND" else 4


def _diagnose_popup_cover_topology_no_submit(installed_root: Path, root: Path) -> int:
    """Inspect controls AFTER exact resume selection; no letter input or submit.

    Refuse unrelated receipts, already-used SUB-0023 and snapshot drift.
    Emit only validated structural names and counts from the native HH popup.
    """
    prior = _read_json(root / _RECEIPT_NAME)
    if (prior.get("opportunity_id") != single._OPP
        or prior.get("vacancy_id") != single._VACANCY
        or prior.get("submission_id") != _NEW_SUBMISSION
        or prior.get("previous_consumed_submission") != "SUB-0022"
        or prior.get("status") != "STOPPED_BEFORE_SEND"
        or prior.get("failure_stage") != "NATIVE_BIND"
        or prior.get("error_class") != "HHApplicationSurfaceError"
        or prior.get("hh_error_code") != "APP_RESUME_INCONSISTENCIES_PRESENT"
        or prior.get("sheet_persistence") !=
            "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"
        or prior.get("dispatch_attempted") or prior.get("hh_reconciliation")
        or prior.get("snapshot_reference") != _PRECLAIM_SNAPSHOT):
        raise RuntimeError("COVER_TOPOLOGY_REQUIRES_EXACT_PRECLAIM_RECEIPT")
    for path in (
        root / "submission-claims" / f"{_NEW_SUBMISSION}.json",
        root / "attempts" / _NEW_SUBMISSION,
    ):
        if path.exists() or path.is_symlink():
            raise RuntimeError("COVER_TOPOLOGY_SUB_ALREADY_CLAIMED")
    frozen = FullVisibleSubmissionSnapshotStore(root / "snapshots-v2").resolve(
        _PRECLAIM_SNAPSHOT,
        expected_opportunity_id=single._OPP,
        expected_submission_id=_NEW_SUBMISSION,
    )
    if (frozen.vacancy_id != single._VACANCY
        or frozen.source_fork_fingerprint != single._FINGERPRINT
        or frozen.full_visible_hash != single._FULL_VISIBLE_HASH):
        raise RuntimeError("COVER_TOPOLOGY_SNAPSHOT_DRIFT")
    result: dict[str, object] = {
        "mode": "HH_POPUP_COVER_TOPOLOGY_NO_SUBMIT",
        "opportunity_id": single._OPP,
        "vacancy_id": single._VACANCY,
        "submission_id": _NEW_SUBMISSION,
        "application_submits": 0, "applicationlog_appends": 0,
        "pipeline_writes": 0, "status": "COVER_TOPOLOGY_UNPROVEN",
    }
    try:
        with temporary_exact_extension(installed_root):
            with BrowserNativeApplicationSurface(
                timeout_seconds=60,
                accepted_target_fingerprint=single._FINGERPRINT,
            ) as browser:
                observation = browser.inspect_popup_cover_structure(
                    vacancy_id=single._VACANCY,
                    target_fingerprint=single._FINGERPRINT,
                    expected_title=single._FAMILY_TITLE,
                )
        if (observation.state != "VACANCY_POPUP_CHOOSER_OBSERVED"
            or observation.observation_scope != "HH_MAGRITTE_RESUME_CARDS"
            or not isinstance(observation.cover_probe, dict)):
            raise RuntimeError("COVER_TOPOLOGY_PROOF_MISSING")
        result["cover_probe"] = observation.cover_probe
        result["status"] = "COVER_TOPOLOGY_OBSERVED_NO_SUBMIT"
    except HHApplicationSurfaceError as exc:
        result["error_code"] = exc.code
    except Exception as exc:
        result["error_class"] = type(exc).__name__
    result["observed_at"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0 if result["status"] == "COVER_TOPOLOGY_OBSERVED_NO_SUBMIT" else 4


def _diagnose_inconsistency_shape_no_submit(installed_root: Path, root: Path) -> int:
    """Anonymous server-state topology of this vacancy, not resume data or a submit.

    Requires exactly the failed SUB-0023 pre-claim receipt and frozen snapshot.
    No approved cover is transmitted, no resume is bound and no click occurs.
    """
    prior = _read_json(root / _RECEIPT_NAME)
    if (prior.get("opportunity_id") != single._OPP
        or prior.get("vacancy_id") != single._VACANCY
        or prior.get("submission_id") != _NEW_SUBMISSION
        or prior.get("previous_consumed_submission") != "SUB-0022"
        or prior.get("status") != "STOPPED_BEFORE_SEND"
        or prior.get("failure_stage") != "NATIVE_BIND"
        or prior.get("error_class") != "HHApplicationSurfaceError"
        or prior.get("hh_error_code") != "APP_RESUME_INCONSISTENCIES_PRESENT"
        or prior.get("sheet_persistence") != "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"
        or prior.get("dispatch_attempted")
        or prior.get("hh_reconciliation")
        or not isinstance(prior.get("snapshot_reference"), str)):
        raise RuntimeError("SHAPE_PROBE_EXACT_PRESEND_RECEIPT_NOT_PROVEN")
    if any(p.exists() or p.is_symlink() for p in (
        root / "submission-claims" / f"{_NEW_SUBMISSION}.json",
        root / "attempts" / _NEW_SUBMISSION,
    )):
        raise RuntimeError("SHAPE_PROBE_NEW_SUB_ALREADY_CLAIMED")
    frozen = FullVisibleSubmissionSnapshotStore(root / "snapshots-v2").resolve(
        prior["snapshot_reference"],
        expected_opportunity_id=single._OPP,
        expected_submission_id=_NEW_SUBMISSION,
    )
    if (frozen.full_visible_hash != single._FULL_VISIBLE_HASH
        or frozen.source_fork_fingerprint != single._FINGERPRINT
        or frozen.vacancy_id != single._VACANCY):
        raise RuntimeError("SHAPE_PROBE_NEW_SNAPSHOT_DRIFT")
    result: dict[str, object] = {
        "mode": "AUTHENTICATED_HH_INCONSISTENCY_SHAPE_NO_SUBMIT",
        "opportunity_id": single._OPP, "vacancy_id": single._VACANCY,
        "submission_id": _NEW_SUBMISSION,
        "application_submits": 0, "applicationlog_appends": 0,
        "pipeline_writes": 0,
        "status": "SHAPE_UNPROVEN",
    }
    try:
        with temporary_exact_extension(installed_root):
            with BrowserNativeApplicationSurface(
                timeout_seconds=45,
                accepted_target_fingerprint=single._FINGERPRINT,
            ) as browser:
                observed = browser.inspect_vacancy_popup(vacancy_id=single._VACANCY)
        shape = observed.inconsistency_shape
        if (not isinstance(shape, dict) or shape.get("schema_version") != 1):
            raise RuntimeError("SHAPE_INVALID")
        result["shape"] = shape
        result["status"] = "HH_INCONSISTENCY_STRUCTURE_OBSERVED_NO_SUBMIT"
    except HHApplicationSurfaceError as exc:
        result["error_code"] = exc.code
    except Exception as exc:
        result["error_class"] = type(exc).__name__
    result["observed_at"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0 if result["status"] == "HH_INCONSISTENCY_STRUCTURE_OBSERVED_NO_SUBMIT" else 4


def main() -> int:
    p = argparse.ArgumentParser(
        description="Exact NEW SUB-0023 after authenticated HH negative; one irreversible attempt"
    )
    p.add_argument("--installed-root", required=True, type=Path)
    p.add_argument("--private-cover-json", required=True, type=Path)
    p.add_argument("--state-root", required=True, type=Path)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--diagnose-failed-bind-no-submit", action="store_true")
    modes.add_argument("--diagnose-inconsistency-shape-no-submit", action="store_true")
    modes.add_argument("--diagnose-popup-cover-topology-no-submit", action="store_true")
    modes.add_argument("--recover-proven-preclaim-bind", action="store_true")
    args = p.parse_args()
    if not args.installed_root.is_dir():
        raise RuntimeError("INSTALLED_EXTENSION_NOT_FOUND")
    root = args.state_root
    _old_consumed_proof(root)
    cover = single._approved_cover(args.private_cover_json)
    if single._hash(cover) != single._COVER_SHA:
        raise RuntimeError("APPROVED_COVER_DRIFT")
    if args.diagnose_failed_bind_no_submit:
        return _diagnose_failed_bind_without_submit(args.installed_root, root, cover)
    if args.diagnose_inconsistency_shape_no_submit:
        return _diagnose_inconsistency_shape_no_submit(args.installed_root, root)
    if args.diagnose_popup_cover_topology_no_submit:
        return _diagnose_popup_cover_topology_no_submit(args.installed_root, root)
    if args.recover_proven_preclaim_bind:
        _prove_preclaim_binding_failure(root)
        attempt_root = root / "attempts" / _NEW_SUBMISSION
        receipt_path = root / _RECEIPT_NAME
        global_claim = root / "submission-claims" / f"{_NEW_SUBMISSION}.json"
    else:
        attempt_root, receipt_path, global_claim = _new_attempt_paths(root)
    confirmed_negative_at = _hh_negative_now(args.installed_root)
    target = ApprovedTarget(single._OPP, single._VACANCY, single._COMPANY, single._TITLE)
    target.validate()

    presented = datetime.now(timezone.utc)
    print("HH NEGATIVE CONFIRMED: OPP-0064 / vacancy 134674373 / original SUB-0022 consumed.", flush=True)
    print("New immutable attempt: SUB-0023, approved Менеджер IT-проектов + accepted cover.", flush=True)
    print("No second click if submission status becomes unknown. Connected Sheets not part of this command.", flush=True)
    typed = input(f"Type exactly {_CONFIRM} to authorize ONE real HH application: ")
    approved = datetime.now(timezone.utc)
    if typed != _CONFIRM or approved <= presented:
        print("NO SEND: local approval not granted", flush=True)
        return 2
    authority = SendAuthority(
        targets=(target,), presented_at=presented.isoformat(),
        approved_at=approved.isoformat(),
        expires_at=(approved + timedelta(minutes=20)).isoformat(),
        source="USER_INTERACTIVE_LOCAL_TERMINAL",
        intent="IRREVERSIBLE_HH_SUBMIT", max_sends=1,
    )
    def trusted(record: SendAuthority) -> bool:
        return record is authority and typed == _CONFIRM
    authority.verify((single._OPP,), trusted_user_decision=trusted,
                     now=datetime.now(timezone.utc))
    # Revalidate exclusive state immediately after fresh user authorization.
    # Preserve the prior receipt before this new attempt can write its own.
    if args.recover_proven_preclaim_bind:
        original, archive = _prove_preclaim_binding_failure(root)
        original.rename(archive)
    _new_attempt_paths(root)

    stage = "PRE_SEND"
    result: dict[str, object] = {
        "opportunity_id": single._OPP, "vacancy_id": single._VACANCY,
        "submission_id": _NEW_SUBMISSION,
        "previous_consumed_submission": "SUB-0022",
        "hh_negative_observed_at": confirmed_negative_at,
        "status": "STOPPED_BEFORE_SEND",
        "sheet_persistence": "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP",
    }
    started_at = datetime.now(timezone.utc)
    try:
        # A genuinely new v2 snapshot identity, NOT a reused SUB-0022 reference.
        reference = single._full_visible_snapshot(
            root, args.installed_root, submission_id=_NEW_SUBMISSION,
        )
        result["snapshot_reference"] = reference
        stage = "NATIVE_BIND"
        with NativeP7HH(args.installed_root, attempt_root) as native:
            authority.verify((single._OPP,), trusted_user_decision=trusted,
                             now=datetime.now(timezone.utc))
            bound = native.bind_exact(
                target, hh_resume_id=single._RESUME_ID,
                submission_id=_NEW_SUBMISSION, cover=cover,
                expected_resume_title=single._FAMILY_TITLE,
            )
            if (bound.state != "TARGET_BOUND_EXACT"
                or bound.hh_resume_id != single._RESUME_ID
                or bound.family_fingerprint != single._FINGERPRINT
                or bound.cover_sha256 != single._COVER_SHA
                or bound.cover_state != "BOUND_EXACT"
                or bound.submit_controls != 1):
                raise P7Stop("RESUMED_EXACT_POPUP_BINDING_DRIFT")

            # The legacy SUB-0022 claim and OPP intent remain immutable.
            # The new globally reserved ID is consumed even on process crash.
            stage = "INTENT_PERSIST"
            _claim_new_submission(global_claim, reference)
            native.persist_intent_once(target, _NEW_SUBMISSION, reference)
            stage = "INTENT_DURABLE"
            result["status"] = "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY"
            submit_result = native.submit_once(
                target, _NEW_SUBMISSION, reference, cover,
            )
            result["hh_reconciliation"] = submit_result.state
            result["dispatch_attempted"] = submit_result.dispatch_attempted
            result["target_used"] = submit_result.target_used
            if (submit_result.state == "SUBMITTED_CONFIRMED"
                and submit_result.dispatch_attempted and submit_result.target_used):
                result["status"] = "SUBMITTED_CONFIRMED"
            elif submit_result.state == "NOT_SUBMITTED_CONFIRMED":
                result["status"] = "NOT_SUBMITTED_CONFIRMED_NO_RETRY"
            else:
                result["status"] = "AMBIGUOUS_NO_RETRY"
    except BaseException as exc:
        result["status"] = (
            "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY"
            if stage in {"INTENT_PERSIST", "INTENT_DURABLE"}
            else "STOPPED_BEFORE_SEND"
        )
        result["failure_stage"] = stage
        result["error_class"] = type(exc).__name__
        if isinstance(exc, HHApplicationSurfaceError):
            result["hh_error_code"] = exc.code
        if isinstance(exc, P7Stop):
            result["p7_reason"] = str(exc)
    result["observed_at"] = datetime.now(timezone.utc).isoformat()
    result["elapsed_seconds"] = round(
        (datetime.now(timezone.utc) - started_at).total_seconds(), 3
    )
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    fd = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    public = {k: v for k, v in result.items() if k not in {"hh_negative_observed_at"}}
    print(json.dumps(public, ensure_ascii=False, indent=2), flush=True)
    return 0 if result["status"] == "SUBMITTED_CONFIRMED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
