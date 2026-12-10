"""P7 fail-closed authorized submission coordinator.

This is a narrow policy/transaction seam for the existing semantic operator,
authenticated BrowserNativeApplicationSurface and connected Sheets adapters.
It does not create a browser transport, credentials, or an authorization record.
The trusted host must provide an independently verified USER send decision and
a concrete backend. Local JSON/CLI switches cannot grant send authority.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping, Protocol
from pathlib import Path

from .cover_editorial_gate import CoverEditorialError, verify_editorial_review
from .cover_format_gate import CoverFormatError, validate_cover_format

_OPP = re.compile(r"^OPP-[0-9]{4,}$")
_VAC = re.compile(r"^[1-9][0-9]{5,15}$")
_SHA = re.compile(r"^sha256:[a-f0-9]{64}$")
_SNAPSHOT = re.compile(
    r"^resume-snapshot:v2:(OPP-[0-9]{4,}):RSNAP2-[a-f0-9]{64}:sha256:[a-f0-9]{64}$"
)
_FORBIDDEN_SOURCES = ("ISSUE", "P7_ENTRY", "PREPARE", "WAVE_1", "AUTOMATION")


class P7Block(ValueError):
    """Only the specific OPP is blocked, with no irreversible action."""


class P7Stop(RuntimeError):
    """Stop the entire batch without retrying an uncertain action."""


@dataclass(frozen=True, slots=True)
class ApprovedTarget:
    opportunity_id: str
    vacancy_id: str
    company: str
    vacancy_title: str

    def validate(self) -> None:
        if not _OPP.fullmatch(self.opportunity_id) or not _VAC.fullmatch(self.vacancy_id):
            raise P7Stop("AUTH_TARGET_ID_INVALID")
        if not self.company.strip() or not self.vacancy_title.strip():
            raise P7Stop("AUTH_TARGET_IDENTITY_INCOMPLETE")


@dataclass(frozen=True, slots=True)
class SendAuthority:
    targets: tuple[ApprovedTarget, ...]
    presented_at: str
    approved_at: str
    expires_at: str
    source: str
    intent: str
    max_sends: int
    superseded: bool = False
    consent_bindings: tuple[tuple[str, str, str, str], ...] = ()

    def verify(
        self, requested: tuple[str, ...], *,
        trusted_user_decision: Callable[["SendAuthority"], bool] | None,
        now: datetime,
    ) -> None:
        # The independent host, not a packet parameter, owns this callback.
        if trusted_user_decision is None or trusted_user_decision(self) is not True:
            raise P7Stop("EXPLICIT_USER_SEND_AUTHORITY_UNVERIFIED")
        if self.intent != "IRREVERSIBLE_HH_SUBMIT" or self.superseded:
            raise P7Stop("AUTH_NOT_SEND_OR_SUPERSEDED")
        if (not self.source.strip()
            or any(word in self.source.upper() for word in _FORBIDDEN_SOURCES)):
            raise P7Stop("AUTH_SOURCE_NOT_USER_SEND")
        if (not self.targets or len(self.targets) > 13
            or type(self.max_sends) is not int
            or not 1 <= self.max_sends <= len(self.targets)):
            raise P7Stop("AUTH_SEND_COUNT_INVALID")
        if len(set((t.opportunity_id, t.vacancy_id) for t in self.targets)) != len(self.targets):
            raise P7Stop("AUTH_DUPLICATE_TARGET")
        if len({t.opportunity_id for t in self.targets}) != len(self.targets):
            raise P7Stop("AUTH_OPP_VACANCY_COLLISION")
        if len({t.vacancy_id for t in self.targets}) != len(self.targets):
            raise P7Stop("AUTH_VACANCY_CROSS_OPP_COLLISION")
        for item in self.targets:
            item.validate()
        if tuple(t.opportunity_id for t in self.targets) != requested:
            raise P7Stop("AUTH_ALLOWLIST_ORDER_OR_SCOPE_MISMATCH")
        try:
            presented, approved, expires = (
                datetime.fromisoformat(v.replace("Z", "+00:00"))
                for v in (self.presented_at, self.approved_at, self.expires_at)
            )
            if any(v.tzinfo is None for v in (presented, approved, expires)):
                raise ValueError("timezone")
        except ValueError as exc:
            raise P7Stop("AUTH_TIME_INVALID") from exc
        now = now.astimezone(timezone.utc)
        if not (presented < approved <= now < expires
                and expires - approved <= timedelta(hours=24)):
            raise P7Stop("AUTH_EXPIRED_OR_NOT_AFTER_PRESENTATION")


@dataclass(frozen=True, slots=True)
class PreSendProof:
    opportunity_id: str
    vacancy_id: str
    company: str
    vacancy_title: str
    q_value: str
    q_formula: str
    checked_at: str
    current_live: bool
    response_allowed: bool
    already_applied: bool
    unanswered_required: tuple[str, ...]
    supported_central: bool
    hh_resume_id: str
    family_id: str
    family_frozen_or_reserved: bool
    immutable_id_verified: bool
    master_protected_parity: bool
    full_visible_hash: str
    master_hash: str
    family_fingerprint: str
    cover_text: str
    cover_sha256: str
    editorial_review: Mapping[str, object]
    full_visible_payload: Mapping[str, object]

    accepted_exact_jd_sha256: str | None = None

    def verify(self, target: ApprovedTarget, *, now: datetime,
               invalidation_store_path: Path | None = None) -> None:
        _check_action3(invalidation_store_path, target, self.accepted_exact_jd_sha256)
        if ((self.opportunity_id, self.vacancy_id, self.company, self.vacancy_title)
            != (target.opportunity_id, target.vacancy_id, target.company, target.vacancy_title)):
            raise P7Stop("CURRENT_TARGET_DIFFERS_FROM_APPROVAL")
        if self.already_applied is True:
            raise P7Block("HH_ALREADY_APPLIED")
        if self.already_applied is not False:
            raise P7Stop("HH_ALREADY_APPLIED_UNKNOWN")
        if (self.current_live is not True or self.response_allowed is not True
            or self.unanswered_required or self.supported_central is not True):
            raise P7Block("CURRENT_HH_ELIGIBILITY_OR_MUST_HAVE_BLOCKED")
        if self.q_value != "Готова" or not self.q_formula.startswith("=IF("):
            raise P7Block("CURRENT_FORMULA_Q_NOT_READY")
        try:
            checked = datetime.fromisoformat(self.checked_at.replace("Z", "+00:00"))
            if checked.tzinfo is None:
                raise ValueError("naive")
        except ValueError as exc:
            raise P7Block("CURRENT_HH_FRESHNESS_INVALID") from exc
        age = (now - checked.astimezone(timezone.utc)).total_seconds()
        if age < -300 or age > 1800:
            raise P7Block("CURRENT_HH_EVIDENCE_STALE")
        if (not self.hh_resume_id or not self.family_id
            or self.family_frozen_or_reserved is not True
            or self.immutable_id_verified is not True
            or self.master_protected_parity is not True
            or not _SHA.fullmatch(self.full_visible_hash)):
            raise P7Stop("HH_FAMILY_IMMUTABILITY_OR_MASTER_PARITY_UNPROVEN")
        if not isinstance(self.cover_text, str) or not _SHA.fullmatch(self.cover_sha256):
            raise P7Block("COVER_DIGEST_MISSING")
        if "sha256:" + hashlib.sha256(self.cover_text.encode("utf-8")).hexdigest() != self.cover_sha256:
            raise P7Block("COVER_TEXT_DIGEST_DRIFT")
        # These are mandatory checks against THIS exact OPP, vacancy and cover.
        try:
            validate_cover_format(self.cover_text)
            verify_editorial_review(
                opportunity_id=self.opportunity_id, vacancy_id=self.vacancy_id,
                cover_text=self.cover_text, review=self.editorial_review,
            )
        except (CoverFormatError, CoverEditorialError) as exc:
            raise P7Block("COVER_FORMAT_OR_EDITORIAL_NOT_APPROVED") from exc
        if not self.full_visible_payload:
            raise P7Stop("FULL_VISIBLE_SNAPSHOT_PAYLOAD_MISSING")
        digest = "sha256:" + hashlib.sha256(json.dumps(
            self.full_visible_payload, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        if digest != self.full_visible_hash:
            raise P7Stop("FULL_VISIBLE_PAYLOAD_HASH_DRIFT")
        if not _SHA.fullmatch(self.master_hash) or not _SHA.fullmatch(self.family_fingerprint):
            raise P7Stop("MASTER_OR_FAMILY_FINGERPRINT_MISSING")


@dataclass(frozen=True, slots=True)
class BoundProof:
    hh_resume_id: str
    family_fingerprint: str
    cover_sha256: str
    state: str
    cover_state: str
    submit_controls: int


@dataclass(frozen=True, slots=True)
class SendResult:
    state: str
    dispatch_attempted: bool
    target_used: bool


class P7Backend(Protocol):
    """Implemented only by authenticated native HH + connected Sheets owners."""
    def current_pipeline(self, opportunity_id: str) -> list[Mapping[str, object]]: ...
    def applicationlog_contains(self, opportunity_id: str) -> bool: ...
    def pre_send(self, target: ApprovedTarget) -> PreSendProof: ...
    def allocate_submission_id(self, target: ApprovedTarget) -> str: ...
    def freeze_v2(self, target: ApprovedTarget, proof: PreSendProof, submission_id: str) -> str: ...
    def resolve_v2(self, reference: str, opportunity_id: str, submission_id: str) -> Mapping[str, object]: ...
    def bind_exact(self, target: ApprovedTarget, proof: PreSendProof, submission_id: str) -> BoundProof: ...
    def persist_intent_once(self, target: ApprovedTarget, submission_id: str, reference: str) -> None: ...
    def submit_once(self, target: ApprovedTarget, submission_id: str, reference: str, cover: str) -> SendResult: ...
    def append_confirmed_log(self, target: ApprovedTarget, submission_id: str, reference: str, cover: str) -> None: ...
    def readback_log(self, target: ApprovedTarget, submission_id: str, reference: str, cover: str) -> bool: ...
    def mark_sent_pipeline(self, target: ApprovedTarget, submitted_at: str) -> None: ...
    def readback_pipeline(self, target: ApprovedTarget, submitted_at: str) -> bool: ...


def submit_authorized(
    requested: tuple[str, ...], *,
    authority: SendAuthority | None,
    trusted_user_decision: Callable[[SendAuthority], bool] | None,
    backend: P7Backend,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    sleep: Callable[[float], None] = time.sleep,
    invalidation_store_path: Path | None = None,
) -> dict[str, object]:
    """One serialized pass. No credential, implicit approval, or automatic retry."""
    if authority is None:
        return {"status": "AUTHORIZATION_PENDING", "items": [],
                "submit_attempts": 0, "submitted_confirmed": 0}
    started = time.monotonic()
    authority.verify(requested, trusted_user_decision=trusted_user_decision, now=now())
    records: list[dict[str, object]] = []
    submitted = attempts = 0
    systemic: str | None = None
    for target in authority.targets:
        if attempts >= authority.max_sends:
            break
        began = time.monotonic()
        attempt_started = False
        item: dict[str, object] = {"opportunity_id": target.opportunity_id,
                                   "vacancy_id": target.vacancy_id}
        try:
            rows = backend.current_pipeline(target.opportunity_id)
            if len(rows) != 1:
                raise P7Stop("PIPELINE_OPP_NOT_UNIQUE")
            row = rows[0]
            if (row.get("opportunity_id") != target.opportunity_id
                or row.get("vacancy_id") != target.vacancy_id
                or row.get("company") != target.company
                or row.get("title") != target.vacancy_title):
                raise P7Stop("PIPELINE_APPROVED_IDENTITY_DRIFT")
            if backend.applicationlog_contains(target.opportunity_id) or row.get("sent_date") or row.get("stage") not in ("", "К отклику"):
                item.update(status="SKIPPED", reason="ALREADY_SENT_NO_RETRY")
            else:
                proof = backend.pre_send(target)
                if authority.consent_bindings:
                    if invalidation_store_path is None:
                        raise P7Stop("LINUX_CONSENT_INVALIDATION_STORE_REQUIRED")
                    expected = next((b for b in authority.consent_bindings if b[0] == target.opportunity_id), None)
                    if expected != (target.opportunity_id, proof.accepted_exact_jd_sha256, proof.cover_sha256, proof.family_id):
                        raise P7Stop("LINUX_CONSENT_CONTENT_DRIFT")
                if invalidation_store_path is None:
                    proof.verify(target, now=now())
                else:
                    proof.verify(target, now=now(), invalidation_store_path=invalidation_store_path)
                # Re-read authoritative identity + history directly before bind.
                if (backend.current_pipeline(target.opportunity_id) != rows
                    or backend.applicationlog_contains(target.opportunity_id)):
                    raise P7Stop("PRE_SEND_PIPELINE_OR_LOG_DRIFT")
                sub = backend.allocate_submission_id(target)
                if not re.fullmatch(r"SUB-[0-9]{4,}", sub):
                    raise P7Stop("SUBMISSION_ID_INVALID")
                ref = backend.freeze_v2(target, proof, sub)
                match = _SNAPSHOT.fullmatch(ref)
                if not match or match.group(1) != target.opportunity_id:
                    raise P7Stop("V2_SNAPSHOT_IDENTITY_INVALID")
                resolved = backend.resolve_v2(ref, target.opportunity_id, sub)
                if (resolved.get("vacancy_id") != target.vacancy_id
                    or resolved.get("full_visible_hash") != proof.full_visible_hash
                    or resolved.get("content_sha256") != ref.rsplit(":", 1)[-1]
                    or resolved.get("master_hash") != proof.master_hash
                    or resolved.get("source_fork_fingerprint") != proof.family_fingerprint
                    or resolved.get("opportunity_id") != target.opportunity_id
                    or resolved.get("submission_id") != sub):
                    raise P7Stop("V2_SNAPSHOT_RESOLUTION_DRIFT")
                bound = backend.bind_exact(target, proof, sub)
                if (bound.hh_resume_id != proof.hh_resume_id
                    or bound.family_fingerprint != proof.family_fingerprint
                    or bound.cover_sha256 != proof.cover_sha256
                    or bound.state != "TARGET_BOUND_EXACT"
                    or bound.cover_state != "BOUND_EXACT"
                    or type(bound.submit_controls) is not int
                    or bound.submit_controls != 1):
                    raise P7Stop("HH_RESUME_OR_COVER_BOUND_WRONG")
                # Consent may expire or be revoked during JD, snapshot and popup
                # preparation. Recheck the original live host decision immediately
                # BEFORE consuming durable intent, even for later batch targets.
                authority.verify(
                    requested, trusted_user_decision=trusted_user_decision, now=now(),
                )
                # Backend must create an exclusive, fsync'ed durable intent BEFORE
                # the first irreversible HH action; repeated intent always refuses.
                _check_action3(invalidation_store_path, target, getattr(proof, "accepted_exact_jd_sha256", None))
                backend.persist_intent_once(target, sub, ref)
                attempts += 1
                attempt_started = True
                item.update(submission_id=sub, snapshot_reference=ref,
                            irreversible_attempt=True, hh_reconciliation="UNKNOWN_PENDING")
                # Intent is already consumed here: a late expiry/withdrawal must
                # STOP rather than click HH or allow an automatic retry.
                authority.verify(
                    requested, trusted_user_decision=trusted_user_decision, now=now(),
                )
                _check_action3(invalidation_store_path, target, getattr(proof, "accepted_exact_jd_sha256", None))
                result = backend.submit_once(target, sub, ref, proof.cover_text)
                item["hh_reconciliation"] = result.state
                if result.state == "SUBMITTED_CONFIRMED" and result.dispatch_attempted and result.target_used:
                    # HH confirmation remains a fact even if Sheets later fails.
                    submitted += 1
                    item["hh_submission_confirmed"] = True
                    # ApplicationLog readback must precede Pipeline U/V/W.
                    backend.append_confirmed_log(target, sub, ref, proof.cover_text)
                    if not backend.readback_log(target, sub, ref, proof.cover_text):
                        raise P7Stop("APPLICATIONLOG_READBACK_FAILED_AFTER_CONFIRMED_SEND")
                    sent_at = now().isoformat()
                    backend.mark_sent_pipeline(target, sent_at)
                    if not backend.readback_pipeline(target, sent_at):
                        raise P7Stop("PIPELINE_SENT_READBACK_FAILED_AFTER_CONFIRMED_SEND")
                    item.update(status="SUBMITTED_CONFIRMED", persist_readback=True)
                    if submitted < authority.max_sends and target != authority.targets[-1]:
                        sleep(5.0)
                elif result.state == "NOT_SUBMITTED_CONFIRMED":
                    item.update(status="NOT_SUBMITTED_CONFIRMED", reason="NO_RETRY")
                else:
                    raise P7Stop("SUBMISSION_STATE_AMBIGUOUS_NO_RETRY")
        except P7Block as exc:
            if attempt_started:
                systemic = "POST_DISPATCH_BLOCKER_UNCERTAIN_NO_RETRY"
                item.update(status="STOPPED_SYSTEMIC", reason=systemic)
            else:
                item.update(status="BLOCKED_ITEM_LOCAL", reason=str(exc))
        except Exception as exc:
            # On any unexpected provider error, stop the WHOLE batch. There is
            # no other transport and no retry of an uncertain attempt.
            systemic = str(exc) if isinstance(exc, P7Stop) else "UNEXPECTED_SYSTEMIC:" + type(exc).__name__
            item.update(status="STOPPED_SYSTEMIC", reason=systemic)
        item["seconds"] = round(time.monotonic() - began, 3)
        records.append(item)
        if systemic:
            break
    return {
        "status": "STOPPED_SAFE" if systemic else "PARTIAL" if submitted < authority.max_sends else "PASS",
        "items": records, "submit_attempts": attempts,
        "submitted_confirmed": submitted, "systemic_stop": systemic,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "production_verified": False,  # only real external host evidence can upgrade
    }


def _check_action3(path: Path | None, target: ApprovedTarget, accepted: str | None) -> None:
    if path is None:
        return
    if not isinstance(accepted, str) or _SHA.fullmatch(accepted) is None:
        raise P7Block("ACTION3_ACCEPTED_JD_HASH_MISSING")
    from hh_retrieval.action3_jd_invalidation import (
        InvalidationStoreError, InvalidatedOpportunityError, assert_not_invalidated,
    )
    try:
        assert_not_invalidated(path, opportunity_id=target.opportunity_id,
                               vacancy_id=target.vacancy_id, accepted_exact_jd_sha256=accepted)
    except InvalidationStoreError as exc:
        raise P7Stop("ACTION3_INVALIDATION_STORE_UNAVAILABLE") from exc
    except InvalidatedOpportunityError as exc:
        raise P7Block("ACTION3_JD_INVALIDATED") from exc


class AuthorizedSubmitCoordinator:
    """Configured facade over the serialized authorized-submit seam."""

    def __init__(self, *, invalidation_store_path: Path | None = None) -> None:
        self.invalidation_store_path = invalidation_store_path

    def submit_authorized(self, requested: tuple[str, ...], **kwargs) -> dict[str, object]:
        return submit_authorized(requested, invalidation_store_path=self.invalidation_store_path,
                                 **kwargs)
