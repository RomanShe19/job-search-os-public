"""One specifically authorized native HH application from a trusted local console.

This is intentionally HH-only. It NEVER claims that connected Google Sheets
has been updated; a confirmed authenticated HH receipt must be reconciled
through the existing connected Google Drive owner afterwards.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobsync_quality.full_visible_submission_snapshot import FullVisibleSubmissionSnapshotStore

from .batch_execution import CANONICAL_FINGERPRINT
from .cover_format_gate import validate_cover_format
from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError
from .hashing import stable_hash
from .hh_strict_resume import (
    full_visible_payload,
    full_visible_resume_hash,
    verify_vacancy_fork,
)
from .issue130_master_projection import (
    MASTER_REVISION_ID,
    MASTER_V2_HASH,
    load_issue130_master_projection,
)
from .issue130_opp0119_live import _read_full_visible
from .semantic_authorized_submit import ApprovedTarget, P7Stop, SendAuthority
from .semantic_p7_native_hh import NativeP7HH

_OPP = "OPP-0064"
_VACANCY = "134674373"
_COMPANY = "Полилог, КГ"
_TITLE = "Руководитель проектов (ИТ)"
_FAMILY_TITLE = "Менеджер IT-проектов"
_RESUME_ID = "3fbdc248ff1139aefa0039ed1f6e733162764b"
_FINGERPRINT = "sha256:e3ca4b78d44f1fad15892e54c4fde899a39a6e2ee8f716183f8976753d9f6bbb"
_FULL_VISIBLE_HASH = "sha256:342488429956e5b6412831022ef5a66e591ace3ab18673eed2c4fe46faa47049"
_COVER_SHA = "sha256:33c5a9eff81418265a7b328092f945b8815310682e7f67ef9b6fcc97c8dcc56c"
_SUBMISSION_ID = "SUB-0022"
_CONFIRM = "SEND OPP-0064"
_SNAPSHOT_REFERENCE = ("resume-snapshot:v2:OPP-0064:"
    "RSNAP2-f282be33ce14816faf0533ec7b006081f92e58cbc5365e602014fa8177ae279b:"
    "sha256:342488429956e5b6412831022ef5a66e591ace3ab18673eed2c4fe46faa47049")


def _hash(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _find_approved_cover(value: object) -> str:
    matches: list[str] = []

    def visit(node: object) -> None:
        if isinstance(node, str) and _hash(node) == _COVER_SHA:
            matches.append(node)
        elif isinstance(node, dict):
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(value)
    unique = set(matches)
    if len(unique) != 1:
        raise RuntimeError("APPROVED_COVER_NOT_FOUND_IN_PRIVATE_FILE")
    return validate_cover_format(unique.pop())


def _approved_cover(path: Path) -> str:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 2_000_000:
        raise RuntimeError("APPROVED_COVER_PRIVATE_SOURCE_MISSING_OR_UNSAFE")
    return _find_approved_cover(json.loads(path.read_text(encoding="utf-8-sig")))


def _full_visible_snapshot(state_root: Path, installed_root: Path, *, submission_id: str = _SUBMISSION_ID) -> str:
    actual_fingerprint = _hash(_RESUME_ID)
    if actual_fingerprint != _FINGERPRINT:
        raise RuntimeError("RESUME_FINGERPRINT_MISMATCH")
    # The native #137 PREPARE path syncs the *installed* extension before
    # every authenticated HH resume GET. The original single-send script
    # incorrectly did its GET before this context and failed with
    # BrowserSpikeTransportError before a snapshot or irreversible intent.
    with temporary_exact_extension(installed_root):
        observed, _private = _read_full_visible(_FINGERPRINT)
    master = load_issue130_master_projection().resume
    verification = verify_vacancy_fork(
        master=master,
        fork=observed.resume,
        current_vacancy_title=_FAMILY_TITLE,
        platform_representation_gaps=observed.platform_representation_gaps,
        platform_derived_fields=observed.platform_derived_fields,
    )
    if (not verification.passed or verification.full_visible_resume_hash != _FULL_VISIBLE_HASH
        or full_visible_resume_hash(observed.resume) != _FULL_VISIBLE_HASH):
        raise RuntimeError("EXACT_IMMUTABLE_FAMILY_FULL_VISIBLE_DRIFT")
    payload = full_visible_payload(observed.resume)
    spec = {
        "opportunity_id": _OPP, "vacancy_id": _VACANCY,
        "family_id": "it_project_delivery", "family_version": 1,
        "operation": "REUSE_IMMUTABLE_SEMANTIC_FAMILY",
        "hh_resume_id": _RESUME_ID, "master_hash": MASTER_V2_HASH,
    }
    store = FullVisibleSubmissionSnapshotStore(state_root / "snapshots-v2")
    snapshot = store.freeze(
        opportunity_id=_OPP, submission_id=submission_id, vacancy_id=_VACANCY,
        source_fork_fingerprint=_FINGERPRINT,
        master_revision=MASTER_REVISION_ID,
        master_hash=MASTER_V2_HASH,
        canonical_base_fingerprint=CANONICAL_FINGERPRINT,
        adaptation_spec_id="RAS-P7-FROZEN-SEMANTIC-REUSE",
        adaptation_spec_hash="sha256:" + stable_hash(spec),
        full_visible_payload=payload,
        full_visible_hash=_FULL_VISIBLE_HASH,
    )
    resolved = store.resolve(
        snapshot.resume_version,
        expected_opportunity_id=_OPP,
        expected_submission_id=submission_id,
    )
    if (resolved.vacancy_id != _VACANCY
        or resolved.source_fork_fingerprint != _FINGERPRINT
        or resolved.master_hash != MASTER_V2_HASH
        or resolved.full_visible_hash != _FULL_VISIBLE_HASH):
        raise RuntimeError("RESOLVED_V2_SNAPSHOT_INCONSISTENT")
    return snapshot.resume_version


def _recover_previous_pre_dispatch_receipt(state_root: Path, *, requested: bool) -> Path:
    """Preserve the failed receipt; never reopen any recorded send intent."""
    path = state_root / "OPP-0064-single-send-result.json"
    archived = state_root / "OPP-0064-pre-dispatch-transport-failure-preserved.json"
    intent = state_root / _OPP / "dispatch-intent.json"
    claim = state_root / "submission-claims" / f"{_SUBMISSION_ID}.json"
    if any(p.is_symlink() for p in (path, archived, intent, claim)):
        raise RuntimeError("LOCAL_STATE_SYMLINK_REFUSED")
    if intent.exists() or claim.exists():
        raise RuntimeError("DURABLE_INTENT_OR_SUBMISSION_CLAIM_EXISTS_NO_RETRY")
    if archived.exists():
        raise RuntimeError("PREVIOUS_RECOVERY_ALREADY_USED_NO_RETRY")
    if not path.exists():
        if requested:
            raise RuntimeError("NO_FAILED_RECEIPT_TO_RECOVER")
        return path
    if not requested:
        raise RuntimeError("PREVIOUS_RECEIPT_EXISTS_USE_EXPLICIT_PRE_DISPATCH_RECOVERY")
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("FAILED_RECEIPT_UNREADABLE_NO_RETRY") from exc
    if (not isinstance(previous, dict)
        or previous.get("opportunity_id") != _OPP
        or previous.get("vacancy_id") != _VACANCY
        or previous.get("submission_id") != _SUBMISSION_ID
        or previous.get("status") != "STOPPED_BEFORE_SEND"
        or previous.get("error_code") != "BrowserSpikeTransportError"
        or previous.get("snapshot_reference")
        or previous.get("hh_reconciliation")
        or previous.get("dispatch_attempted")
        or previous.get("sheet_persistence") != "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"):
        raise RuntimeError("RECOVERY_REQUIRES_EXACT_PROVEN_PRE_DISPATCH_FAILURE")
    # Windows Path.rename refuses overwriting an existing archive.
    path.rename(archived)
    return path


def _recover_snapshot_form_gate_once(state_root: Path) -> Path:
    """Third launch only after two independently evidenced pre-dispatch failures.

    The first, generic browser transport receipt was already archived after
    the second launch; the current second-launch receipt has a valid v2
    snapshot, was stopped before binding/intent, and must be preserved too.
    This is not general retry support.
    """
    old = state_root / "OPP-0064-pre-dispatch-transport-failure-preserved.json"
    live = state_root / "OPP-0064-single-send-result.json"
    archive = state_root / "OPP-0064-pre-dispatch-snapshot-form-gate-preserved.json"
    intent = state_root / _OPP / "dispatch-intent.json"
    claim = state_root / "submission-claims" / f"{_SUBMISSION_ID}.json"
    snapshot = state_root / "snapshots-v2" / (
        "RSNAP2-f282be33ce14816faf0533ec7b006081f92e58cbc5365e602014fa8177ae279b.json"
    )
    paths = (old, live, archive, intent, claim, snapshot)
    if any(p.is_symlink() for p in paths):
        raise RuntimeError("P7_SNAPSHOT_RECOVERY_LOCAL_SYMLINK_REFUSED")
    if intent.exists() or claim.exists():
        raise RuntimeError("P7_IRREVERSIBLE_INTENT_OR_CLAIM_EXISTS_NO_RETRY")
    if archive.exists():
        raise RuntimeError("P7_SNAPSHOT_RECOVERY_ALREADY_CONSUMED_NO_RETRY")
    if not old.is_file() or not live.is_file() or not snapshot.is_file():
        raise RuntimeError("P7_PROVEN_TWO_PRESEND_RECEIPTS_AND_SNAPSHOT_REQUIRED")
    try:
        first = json.loads(old.read_text(encoding="utf-8"))
        second = json.loads(live.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("P7_SNAPSHOT_RECOVERY_RECEIPTS_UNREADABLE") from exc
    if (not isinstance(first, dict)
        or first.get("opportunity_id") != _OPP
        or first.get("vacancy_id") != _VACANCY
        or first.get("submission_id") != _SUBMISSION_ID
        or first.get("status") != "STOPPED_BEFORE_SEND"
        or first.get("error_code") != "BrowserSpikeTransportError"
        or first.get("snapshot_reference")
        or not isinstance(second, dict)
        or second.get("opportunity_id") != _OPP
        or second.get("vacancy_id") != _VACANCY
        or second.get("submission_id") != _SUBMISSION_ID
        or second.get("status") != "STOPPED_BEFORE_SEND"
        or second.get("error_code") != "P7Stop"
        or second.get("failure_stage") != "SNAPSHOT_FROZEN"
        or second.get("snapshot_reference") != _SNAPSHOT_REFERENCE
        or second.get("hh_reconciliation")
        or second.get("dispatch_attempted")
        or second.get("sheet_persistence") != "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"):
        raise RuntimeError("P7_PRE_DISPATCH_RECOVERY_EVIDENCE_MISMATCH")
    store = FullVisibleSubmissionSnapshotStore(state_root / "snapshots-v2")
    frozen = store.resolve(
        _SNAPSHOT_REFERENCE,
        expected_opportunity_id=_OPP,
        expected_submission_id=_SUBMISSION_ID,
    )
    if frozen.vacancy_id != _VACANCY or frozen.full_visible_hash != _FULL_VISIBLE_HASH:
        raise RuntimeError("P7_EXISTING_V2_SNAPSHOT_INCONSISTENT")
    live.rename(archive)
    return live


def _recover_three_proven_pre_send_failures(state_root: Path) -> Path:
    """One last exact recovery only after three pre-intent failures; preserve all receipts.

    This is authorization-scoped to OPP-0064 and the immutable SUB-0022.
    A later confirmed/ambiguous or partly durable action is never recoverable.
    """
    first = state_root / "OPP-0064-pre-dispatch-transport-failure-preserved.json"
    second = state_root / "OPP-0064-pre-dispatch-snapshot-form-gate-preserved.json"
    third = state_root / "OPP-0064-single-send-result.json"
    archive = state_root / "OPP-0064-pre-dispatch-native-binding-failure-preserved.json"
    intent = state_root / _OPP / "dispatch-intent.json"
    claim = state_root / "submission-claims" / f"{_SUBMISSION_ID}.json"
    paths = (first, second, third, archive, intent, claim)
    if any(p.is_symlink() for p in paths):
        raise RuntimeError("NATIVE_POPUP_RECOVERY_SYMLINK_REFUSED")
    if intent.exists() or claim.exists() or archive.exists():
        raise RuntimeError("NATIVE_POPUP_RECOVERY_CONSUMED_OR_INTENT_EXISTS")
    if not all(p.is_file() for p in (first, second, third)):
        raise RuntimeError("NATIVE_POPUP_RECOVERY_THREE_RECEIPTS_REQUIRED")
    try:
        a, b, c = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in (first, second, third)
        ]
    except (OSError, ValueError) as exc:
        raise RuntimeError("NATIVE_POPUP_RECOVERY_RECEIPTS_UNREADABLE") from exc
    required = {"opportunity_id": _OPP, "vacancy_id": _VACANCY,
                "submission_id": _SUBMISSION_ID,
                "status": "STOPPED_BEFORE_SEND"}
    if (not all(isinstance(row, dict) and
                all(row.get(key) == value for key, value in required.items())
                for row in (a, b, c))
        or a.get("error_code") != "BrowserSpikeTransportError"
        or a.get("snapshot_reference")
        or b.get("error_code") != "P7Stop"
        or b.get("failure_stage") != "SNAPSHOT_FROZEN"
        or b.get("snapshot_reference") != _SNAPSHOT_REFERENCE
        or c.get("error_code") != "HHApplicationSurfaceError"
        or c.get("failure_stage") != "NATIVE_FORM_BIND"
        or c.get("snapshot_reference") != _SNAPSHOT_REFERENCE
        or any(x.get("hh_reconciliation") or x.get("dispatch_attempted")
               for x in (a, b, c))
        or any(x.get("sheet_persistence") !=
               "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP"
               for x in (a, b, c))):
        raise RuntimeError("NATIVE_POPUP_RECOVERY_PRE_SEND_PROOF_MISMATCH")
    store = FullVisibleSubmissionSnapshotStore(state_root / "snapshots-v2")
    snapshot = store.resolve(
        _SNAPSHOT_REFERENCE, expected_opportunity_id=_OPP,
        expected_submission_id=_SUBMISSION_ID,
    )
    if (snapshot.vacancy_id != _VACANCY
        or snapshot.full_visible_hash != _FULL_VISIBLE_HASH):
        raise RuntimeError("NATIVE_POPUP_RECOVERY_SNAPSHOT_DRIFT")
    third.rename(archive)
    return third


def _diagnose_native_binding_only(installed_root: Path, state_root: Path, cover: str) -> int:
    """Narrow repair diagnostic: exact HH bind, zero submit, no intent, no Sheet IO.

    Use after a pre-dispatch failure; unlike submit mode, this does not archive
    any receipts or consume the one-time recovery allowance. Exact error codes
    are safe bounded codes from the accepted application surface.
    """
    target = ApprovedTarget(_OPP, _VACANCY, _COMPANY, _TITLE)
    target.validate()
    intent = state_root / _OPP / "dispatch-intent.json"
    claim = state_root / "submission-claims" / f"{_SUBMISSION_ID}.json"
    if any(p.exists() or p.is_symlink() for p in (intent, claim)):
        raise RuntimeError("DIAGNOSTIC_REFUSED_DURABLE_DISPATCH_STATE")
    evidence: dict[str, object] = {
        "mode": "NATIVE_BIND_ONLY_NO_SUBMIT",
        "opportunity_id": _OPP,
        "vacancy_id": _VACANCY,
        "application_submits": 0,
        "applicationlog_appends": 0,
        "pipeline_writes": 0,
    }
    try:
        with NativeP7HH(installed_root, state_root) as native:
            bound = native.bind_exact(
                target, hh_resume_id=_RESUME_ID,
                submission_id=_SUBMISSION_ID, cover=cover,
                expected_resume_title=_FAMILY_TITLE,
            )
            if (bound.hh_resume_id != _RESUME_ID
                or bound.family_fingerprint != _FINGERPRINT
                or bound.cover_sha256 != _COVER_SHA
                or bound.state != "TARGET_BOUND_EXACT"
                or bound.cover_state != "BOUND_EXACT"
                or bound.submit_controls != 1):
                raise P7Stop("DIAGNOSTIC_EXACT_BINDING_DRIFT")
            evidence["status"] = "EXACT_BIND_OK_NO_SUBMIT"
    except (HHApplicationSurfaceError, P7Stop) as exc:
        evidence["status"] = "NATIVE_BIND_BLOCKED_NO_SUBMIT"
        evidence["error_class"] = type(exc).__name__
        reason = exc.code if isinstance(exc, HHApplicationSurfaceError) else str(exc)
        if re.fullmatch(r"[A-Z][A-Z0-9_]{3,120}", reason):
            evidence["error_code"] = reason
    print(json.dumps(evidence, ensure_ascii=False, indent=2), flush=True)
    return 0 if evidence["status"] == "EXACT_BIND_OK_NO_SUBMIT" else 4


def _reconcile_existing_intent_read_only(installed_root: Path, state_root: Path) -> int:
    """Read-only authenticated HH server-state reconciliation; NEVER sends.

    Existing durable intent and exclusive claim are evidence to preserve,
    NOT authorizations to retry or mutate Google Sheets. No receipt/state
    file is written here, even when HH confirms the vacancy application.
    """
    receipt_path = state_root / "OPP-0064-single-send-result.json"
    intent = state_root / _OPP / "dispatch-intent.json"
    claim = state_root / "submission-claims" / f"{_SUBMISSION_ID}.json"
    paths = (receipt_path, intent, claim)
    if any(p.is_symlink() or not p.is_file() for p in paths):
        raise RuntimeError("RECONCILIATION_REQUIRES_EXACT_EXISTING_INTENT_CLAIM_RECEIPT")
    if not installed_root.is_dir():
        raise RuntimeError("RECONCILIATION_INSTALLED_EXTENSION_MISSING")
    try:
        old = json.loads(receipt_path.read_text(encoding="utf-8"))
        intent_data = json.loads(intent.read_text(encoding="utf-8"))
        claim_data = json.loads(claim.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("RECONCILIATION_LOCAL_EVIDENCE_UNREADABLE") from exc
    expected = {
        "opportunity_id": _OPP, "vacancy_id": _VACANCY,
        "submission_id": _SUBMISSION_ID,
    }
    if (not all(isinstance(item, dict) and all(item.get(k) == v for k, v in expected.items())
                for item in (old, intent_data, claim_data))
        or old.get("status") != "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY"
        or old.get("error_code") != "HHApplicationSurfaceError"
        or old.get("hh_error_code") != "APP_POPUP_MODAL_NOT_UNIQUE"
        or old.get("failure_stage") != "INTENT_DURABLE"
        or old.get("snapshot_reference") != _SNAPSHOT_REFERENCE
        or old.get("hh_reconciliation")
        or intent_data != claim_data
        or intent_data.get("snapshot_reference") != _SNAPSHOT_REFERENCE
        or intent_data.get("hh_resume_fingerprint") != _FINGERPRINT
        or intent_data.get("cover_sha256") != _COVER_SHA
        or intent_data.get("irreversible_dispatch_or_unknown_after_crash") is not True):
        raise RuntimeError("RECONCILIATION_INTENT_RECEIPT_IDENTITY_MISMATCH")
    store = FullVisibleSubmissionSnapshotStore(state_root / "snapshots-v2")
    frozen = store.resolve(_SNAPSHOT_REFERENCE,
        expected_opportunity_id=_OPP, expected_submission_id=_SUBMISSION_ID)
    if frozen.vacancy_id != _VACANCY or frozen.full_visible_hash != _FULL_VISIBLE_HASH:
        raise RuntimeError("RECONCILIATION_FROZEN_SNAPSHOT_DRIFT")

    result: dict[str, object] = {
        "mode": "POST_DURABLE_INTENT_READ_ONLY",
        "opportunity_id": _OPP, "vacancy_id": _VACANCY,
        "submission_id": _SUBMISSION_ID,
        "previous_status": old["status"],
        "snapshot_reference": _SNAPSHOT_REFERENCE,
        "application_submits": 0,
        "applicationlog_appends": 0, "pipeline_writes": 0,
        "state": "HH_RECONCILIATION_UNPROVEN",
    }
    try:
        with temporary_exact_extension(installed_root):
            with BrowserNativeApplicationSurface(
                timeout_seconds=45, accepted_target_fingerprint=_FINGERPRINT,
            ) as browser:
                observation = browser.inspect_form(
                    url=f"https://hh.ru/applicant/vacancy_response?vacancyId={_VACANCY}",
                    vacancy_id=_VACANCY,
                )
        exact_used = _RESUME_ID in observation.used_server_resume_ids
        if (observation.vacancy_id != _VACANCY
            or observation.vacancy_title != _TITLE):
            result["state"] = "HH_VACANCY_IDENTITY_UNPROVEN"
        elif observation.already_applied is True and exact_used:
            result["state"] = "HH_APPLIED_EXACT_RESUME_CONFIRMED"
        elif observation.already_applied is False and not exact_used:
            result["state"] = "HH_NOT_APPLIED_CONFIRMED"
        else:
            result["state"] = "HH_STATE_AMBIGUOUS_NO_RETRY"
        result["already_applied"] = observation.already_applied
        result["target_resume_used"] = exact_used
        result["used_resume_count"] = len(observation.used_server_resume_ids)
        result["vacancy_title_matches"] = observation.vacancy_title == _TITLE
    except HHApplicationSurfaceError as exc:
        result["error_code"] = exc.code
    except Exception as exc:
        result["error_class"] = type(exc).__name__
    result["observed_at"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    # HH negative or positive proof is diagnostic, NOT authority to retry.
    return 0 if result["state"] in {
        "HH_APPLIED_EXACT_RESUME_CONFIRMED", "HH_NOT_APPLIED_CONFIRMED"
    } else 4


def main() -> int:
    parser = argparse.ArgumentParser(description="Exact single HH OPP-0064 submission; no Sheets writes")
    parser.add_argument("--installed-root", type=Path, required=True)
    parser.add_argument("--private-cover-json", type=Path, required=True)
    parser.add_argument("--state-root", type=Path, required=True)
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--recover-proven-pre-dispatch-transport", action="store_true")
    recovery.add_argument("--recover-proven-snapshot-form-gate", action="store_true")
    recovery.add_argument("--diagnose-native-binding-only", action="store_true")
    recovery.add_argument("--recover-proven-native-binding-failure", action="store_true")
    recovery.add_argument("--reconcile-existing-intent-read-only", action="store_true")
    args = parser.parse_args()
    state_root = args.state_root
    if state_root.is_symlink():
        raise RuntimeError("STATE_ROOT_SYMLINK_FORBIDDEN")
    if args.reconcile_existing_intent_read_only:
        return _reconcile_existing_intent_read_only(args.installed_root, state_root)
    # Prior receipt stays immutable until the same target is explicitly
    # re-confirmed by the person at this local console.
    receipt_path = state_root / "OPP-0064-single-send-result.json"
    if (state_root / _OPP / "dispatch-intent.json").exists():
        raise RuntimeError("PREVIOUS_INTENT_EXISTS_NO_RETRY")
    if (state_root / "submission-claims" / f"{_SUBMISSION_ID}.json").exists():
        raise RuntimeError("PREVIOUS_SUBMISSION_ID_CLAIM_NO_RETRY")
    if ((state_root / "OPP-0064-pre-dispatch-native-binding-failure-preserved.json").exists()
        and not args.diagnose_native_binding_only):
        raise RuntimeError("NATIVE_POPUP_RECOVERY_ALREADY_USED_NO_RETRY")
    if ((state_root / "OPP-0064-pre-dispatch-snapshot-form-gate-preserved.json").exists()
        and not args.diagnose_native_binding_only
        and not args.recover_proven_native_binding_failure):
        raise RuntimeError("SNAPSHOT_GATE_RECOVERY_ALREADY_USED_NO_RETRY")
    if ((state_root / "OPP-0064-pre-dispatch-transport-failure-preserved.json").exists()
        and not args.recover_proven_snapshot_form_gate
        and not args.diagnose_native_binding_only
        and not args.recover_proven_native_binding_failure):
        raise RuntimeError("PREVIOUS_RECOVERY_ALREADY_USED_NO_RETRY")
    if (receipt_path.exists()
        and not args.recover_proven_pre_dispatch_transport
        and not args.recover_proven_snapshot_form_gate
        and not args.diagnose_native_binding_only
        and not args.recover_proven_native_binding_failure):
        raise RuntimeError("PREVIOUS_RECEIPT_EXISTS_NO_RETRY")
    if not args.installed_root.is_dir():
        raise RuntimeError("INSTALLED_EXTENSION_DIRECTORY_MISSING")

    cover = _approved_cover(args.private_cover_json)
    if _hash(cover) != _COVER_SHA:
        raise RuntimeError("EXACT_COVER_DRIFT")
    if args.diagnose_native_binding_only:
        return _diagnose_native_binding_only(args.installed_root, state_root, cover)

    target = ApprovedTarget(_OPP, _VACANCY, _COMPANY, _TITLE)
    target.validate()
    presented = datetime.now(timezone.utc)
    print(f"РАЗРЕШЁН РОВНО ОДИН HH-ОТКЛИК: {_OPP} / {_COMPANY} / {_TITLE}", flush=True)
    print(f"https://hh.ru/vacancy/{_VACANCY}", flush=True)
    print("Резюме: Менеджер IT-проектов (не изменять); письмо: утверждённый SHA-256.", flush=True)
    print("Это необратимое действие. При любом неоднозначном исходе повтор запрещён.", flush=True)
    typed = input(f"Введите точно «{_CONFIRM}» для разрешения отправки: ")
    approved = datetime.now(timezone.utc)
    if typed != _CONFIRM or approved <= presented:
        print("ОТПРАВКА ОТМЕНЕНА. Никаких HH-действий не выполнялось.", flush=True)
        return 2
    authority = SendAuthority(
        targets=(target,),
        presented_at=presented.isoformat(),
        approved_at=approved.isoformat(),
        expires_at=(approved + timedelta(minutes=20)).isoformat(),
        source="USER_INTERACTIVE_LOCAL_TERMINAL",
        intent="IRREVERSIBLE_HH_SUBMIT",
        max_sends=1,
    )
    def trusted_user_decision(record: SendAuthority) -> bool:
        return record is authority and typed == _CONFIRM
    authority.verify((_OPP,), trusted_user_decision=trusted_user_decision,
                     now=datetime.now(timezone.utc))

    # This executes only after fresh interactive consent and checks the old
    # receipt + both no-retry intent/claim markers before preserving it.
    if args.recover_proven_native_binding_failure:
        _recover_three_proven_pre_send_failures(state_root)
    elif args.recover_proven_snapshot_form_gate:
        _recover_snapshot_form_gate_once(state_root)
    else:
        _recover_previous_pre_dispatch_receipt(
            state_root, requested=args.recover_proven_pre_dispatch_transport,
        )
    state_root.mkdir(parents=True, exist_ok=True)
    stage = "RESUME_READBACK"
    record: dict[str, object] = {
        "opportunity_id": _OPP,
        "vacancy_id": _VACANCY,
        "submission_id": _SUBMISSION_ID,
        "resume_fingerprint": _FINGERPRINT,
        "cover_sha256": _COVER_SHA,
        "authority_source": "USER_INTERACTIVE_LOCAL_TERMINAL",
        "approved_at": approved.isoformat(),
        "status": "NOT_ATTEMPTED",
        "sheet_persistence": "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP",
    }
    try:
        reference = _full_visible_snapshot(state_root, args.installed_root)
        record["snapshot_reference"] = reference
        stage = "NATIVE_EXTENSION_ENTER"
        with NativeP7HH(args.installed_root, state_root) as native:
            stage = "NATIVE_FORM_BIND"
            authority.verify((_OPP,), trusted_user_decision=trusted_user_decision,
                             now=datetime.now(timezone.utc))
            bound = native.bind_exact(target, hh_resume_id=_RESUME_ID,
                                      submission_id=_SUBMISSION_ID, cover=cover,
                                      expected_resume_title=_FAMILY_TITLE)
            if (bound.state != "TARGET_BOUND_EXACT" or bound.cover_state != "BOUND_EXACT"
                or bound.hh_resume_id != _RESUME_ID or bound.cover_sha256 != _COVER_SHA
                or bound.family_fingerprint != _FINGERPRINT or bound.submit_controls != 1):
                raise RuntimeError("NATIVE_BINDING_WRONG_TARGET_OR_COVER")
            stage = "INTENT_PERSIST"
            native.persist_intent_once(target, _SUBMISSION_ID, reference)
            stage = "INTENT_DURABLE"
            record["status"] = "UNKNOWN_AFTER_DURABLE_INTENT"
            print("Диспетчеризация одного HH-отклика; повторный запуск запрещён.", flush=True)
            result = native.submit_once(target, _SUBMISSION_ID, reference, cover)
            record["hh_reconciliation"] = result.state
            record["dispatch_attempted"] = result.dispatch_attempted
            record["target_used"] = result.target_used
            if result.state == "SUBMITTED_CONFIRMED" and result.dispatch_attempted and result.target_used:
                record["status"] = "SUBMITTED_CONFIRMED"
            elif result.state == "NOT_SUBMITTED_CONFIRMED":
                record["status"] = "NOT_SUBMITTED_CONFIRMED_NO_RETRY"
            else:
                record["status"] = "AMBIGUOUS_NO_RETRY"
    except BaseException as exc:
        record["status"] = (
            "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY"
            if stage in {"INTENT_PERSIST", "INTENT_DURABLE"}
            else "STOPPED_BEFORE_SEND"
        )
        record["error_code"] = type(exc).__name__
        record["failure_stage"] = stage
        if isinstance(exc, P7Stop) and re.fullmatch(r"[A-Z][A-Z0-9_]{3,120}", str(exc)):
            record["p7_reason"] = str(exc)
        if isinstance(exc, HHApplicationSurfaceError):
            if re.fullmatch(r"[A-Z][A-Z0-9_]{3,120}", exc.code):
                record["hh_error_code"] = exc.code
        # Error messages are intentionally not published: HH/browser exceptions
        # may contain private paths or account-bearing URLs.
    record["observed_at"] = datetime.now(timezone.utc).isoformat()
    data = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    fd = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    safe = {k: record[k] for k in (
        "opportunity_id", "vacancy_id", "submission_id", "status", "hh_reconciliation",
        "snapshot_reference", "sheet_persistence", "error_code", "failure_stage", "p7_reason", "hh_error_code",
    ) if k in record}
    print(json.dumps(safe, ensure_ascii=False, indent=2), flush=True)
    return 0 if record["status"] == "SUBMITTED_CONFIRMED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
