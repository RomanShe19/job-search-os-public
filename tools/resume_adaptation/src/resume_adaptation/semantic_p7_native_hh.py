"""P7 authenticated HH bind/one-shot dispatch, owned by the existing native host.

No CLI, authorization token, Sheets bypass, or new transport. The trusted P7
coordinator must have independently verified exact user consent and the live
PRE_SEND proof/snapshot before calling this narrow bridge.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface
from .semantic_authorized_submit import ApprovedTarget, BoundProof, P7Stop, SendResult

_SHA = "sha256:"
_SUB = re.compile(r"SUB-[0-9]{4,}")
_SNAPSHOT = re.compile(r"resume-snapshot:v2:OPP-[0-9]{4,}:RSNAP2-[a-f0-9]{64}:sha256:[a-f0-9]{64}")


def _digest(value: str) -> str:
    return _SHA + hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class NativeP7HH:
    """One native Chromium session at a time; durable intent before dispatch."""

    installed_root: Path
    state_root: Path
    surface_factory: Callable[..., object] | None = None
    extension_context: Callable[[], AbstractContextManager] | None = None
    _extension: AbstractContextManager | None = field(default=None, init=False)
    _browser: BrowserNativeApplicationSurface | None = field(default=None, init=False)
    _bound: tuple[ApprovedTarget, str, str, str] | None = field(default=None, init=False)
    _intent: tuple[str, str, str] | None = field(default=None, init=False)

    def __enter__(self) -> "NativeP7HH":
        if self._extension is not None:
            raise P7Stop("P7_EXTENSION_ALREADY_ENTERED")
        if self.state_root.is_symlink():
            raise P7Stop("P7_INTENT_ROOT_SYMLINK")
        self._extension = (self.extension_context() if self.extension_context
                           else temporary_exact_extension(self.installed_root))
        try:
            self._extension.__enter__()
        except BaseException:
            self._extension = None
            raise
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        try:
            self._close_browser()
        finally:
            # Restore original installed extension even if browser cleanup fails.
            if self._extension is not None:
                ctx = self._extension
                self._extension = None
                ctx.__exit__(exc_type, exc, tb)

    def _close_browser(self) -> None:
        browser = self._browser
        self._browser = None
        self._bound = None
        self._intent = None
        if browser is not None:
            browser.__exit__(None, None, None)

    def bind_exact(
        self, target: ApprovedTarget, *,
        hh_resume_id: str, submission_id: str, cover: str,
        expected_resume_title: str,
    ) -> BoundProof:
        target.validate()
        if self._extension is None:
            raise P7Stop("P7_EXTENSION_NOT_ENTERED")
        if self._browser is not None or self._bound is not None:
            raise P7Stop("P7_ACTIVE_HH_BIND_REUSE_REFUSED")
        if (self.state_root / target.opportunity_id / "dispatch-intent.json").exists():
            raise P7Stop("P7_PREVIOUS_INTENT_NO_RETRY")
        if (not hh_resume_id or not isinstance(cover, str)
            or not cover or not _SUB.fullmatch(submission_id)):
            raise P7Stop("P7_HH_BIND_ARGUMENT_INVALID")
        fingerprint = _digest(hh_resume_id)
        # The authenticated PREPARE #137 proved the exact resume/cover in
        # the ordinary vacancy popup, not in /applicant/vacancy_response.
        # The latter has no target control (APP_TARGET_CONTROL_MISSING).
        if not expected_resume_title.strip():
            raise P7Stop("P7_EXPECTED_RESUME_TITLE_MISSING")
        surface_factory = self.surface_factory or BrowserNativeApplicationSurface
        browser = surface_factory(
            timeout_seconds=90, accepted_target_fingerprint=fingerprint,
        )
        self._browser = browser
        try:
            browser.__enter__()
            bound = browser.bind_popup_target(
                vacancy_id=target.vacancy_id,
                target_fingerprint=fingerprint,
                submission_id=submission_id,
                expected_title=expected_resume_title,
                cover_text=cover,
            )
            if (bound.state != "TARGET_BOUND_EXACT"
                or bound.vacancy_id != target.vacancy_id
                or bound.target_fingerprint != fingerprint
                or bound.bound_resume_id != hh_resume_id
                or bound.submission_id != submission_id
                or bound.cover_state != "BOUND_EXACT"
                or bound.cover_required is not True
                or bound.cover_sha256 != _digest(cover)
                or bound.submit_control_count != 1):
                raise P7Stop("P7_CURRENT_NATIVE_TARGET_COVER_BIND_DRIFT")
            self._bound = (target, submission_id, fingerprint, _digest(cover))
            return BoundProof(
                hh_resume_id=hh_resume_id, family_fingerprint=fingerprint,
                cover_sha256=_digest(cover), state=bound.state,
                cover_state=bound.cover_state, submit_controls=bound.submit_control_count,
            )
        except BaseException:
            self._close_browser()
            raise

    def persist_intent_once(
        self, target: ApprovedTarget, submission_id: str, reference: str,
    ) -> None:
        if (self._browser is None or self._bound is None
            or self._bound[0] != target or self._bound[1] != submission_id
            or self._intent is not None):
            raise P7Stop("P7_INTENT_REQUIRES_UNCONSUMED_EXACT_BIND")
        if (not _SNAPSHOT.fullmatch(reference)
            or reference.split(":")[2] != target.opportunity_id):
            raise P7Stop("P7_INTENT_REQUIRES_TARGET_V2_SNAPSHOT")
        if self.state_root.is_symlink():
            raise P7Stop("P7_INTENT_ROOT_SYMLINK")
        folder = self.state_root / target.opportunity_id
        folder.mkdir(parents=True, exist_ok=True)
        if folder.is_symlink():
            raise P7Stop("P7_INTENT_FOLDER_SYMLINK")
        intent_path = folder / "dispatch-intent.json"
        if intent_path.is_symlink():
            raise P7Stop("P7_INTENT_SYMLINK")
        record = {
            "schema_version": 1,
            "opportunity_id": target.opportunity_id, "vacancy_id": target.vacancy_id,
            "submission_id": submission_id, "snapshot_reference": reference,
            "hh_resume_fingerprint": self._bound[2], "cover_sha256": self._bound[3],
            "irreversible_dispatch_or_unknown_after_crash": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
        claim_dir = self.state_root / "submission-claims"
        claim_dir.mkdir(parents=True, exist_ok=True)
        if claim_dir.is_symlink():
            raise P7Stop("P7_SUBMISSION_CLAIM_DIR_SYMLINK")
        # Cross-OPP exclusive claim: a crashed or ambiguous SUB-ID is never reused.
        claim_path = claim_dir / f"{submission_id}.json"
        if claim_path.is_symlink():
            raise P7Stop("P7_SUBMISSION_CLAIM_SYMLINK")
        try:
            claim_fd = os.open(claim_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise P7Stop("P7_SUBMISSION_ID_ALREADY_CLAIMED") from exc
        with os.fdopen(claim_fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        # Never remove a claim after a failure: err on the side of no dispatch.
        try:
            fd = os.open(intent_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise P7Stop("P7_PREVIOUS_INTENT_NO_RETRY") from exc
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        self._intent = (target.opportunity_id, submission_id, reference)

    def submit_once(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> SendResult:
        if (self._browser is None or self._bound is None
            or self._bound[0] != target or self._bound[1] != submission_id
            or self._bound[3] != _digest(cover)
            or self._intent != (target.opportunity_id, submission_id, reference)):
            raise P7Stop("P7_NATIVE_DISPATCH_WITHOUT_DURABLE_EXACT_INTENT")
        url = f"https://hh.ru/vacancy/{target.vacancy_id}"
        try:
            result = self._browser.submit_once(
                url=url, vacancy_id=target.vacancy_id,
                target_fingerprint=self._bound[2], submission_id=submission_id,
                snapshot_reference=reference, cover_text=cover,
            )
            if (result.vacancy_id != target.vacancy_id
                or result.submission_id != submission_id
                or result.target_fingerprint != self._bound[2]):
                raise P7Stop("P7_NATIVE_RECONCILIATION_IDENTITY_DRIFT")
            if result.state not in {
                "SUBMITTED_CONFIRMED", "NOT_SUBMITTED_CONFIRMED", "AMBIGUOUS",
            }:
                raise P7Stop("P7_NATIVE_RECONCILIATION_UNEXPECTED_STATE")
            if result.state == "SUBMITTED_CONFIRMED" and (
                result.dispatch_attempted is not True or result.target_used is not True
            ):
                raise P7Stop("P7_NATIVE_CONFIRMED_TARGET_UNPROVEN")
            return SendResult(result.state, result.dispatch_attempted, result.target_used is True)
        finally:
            # A one-shot attempt consumes the session whether confirmed or unknown.
            self._close_browser()
