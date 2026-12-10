"""Synthetic one-shot coordinator tests: no native HH or Google Sheets calls."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from resume_adaptation.semantic_authorized_submit import (
    ApprovedTarget, BoundProof, SendAuthority, SendResult, submit_authorized,
)

TARGET = ApprovedTarget("OPP-0099", "123456789", "Synthetic Corp", "Synthetic Role")
COVER = "Synthetic cover"
FAMILY = "sha256:" + "a" * 64
MASTER = "sha256:" + "b" * 64
FULL = "sha256:" + "c" * 64
REF = "resume-snapshot:v2:OPP-0099:RSNAP2-" + "d" * 64 + ":sha256:" + "e" * 64


class SyntheticBackend:
    def __init__(self, clock: list[datetime], *, expire_on: str | None = None):
        self.clock = clock
        self.expire_on = expire_on
        self.intent_calls = 0
        self.hh_calls = 0
        self.events: list[str] = []

    def current_pipeline(self, opp):
        self.events.append("pipeline_read")
        return [{"opportunity_id": TARGET.opportunity_id,
                 "vacancy_id": TARGET.vacancy_id,
                 "company": TARGET.company, "title": TARGET.vacancy_title,
                 "stage": "К отклику", "sent_date": ""}]

    def applicationlog_contains(self, opp):
        return False

    def pre_send(self, target):
        self.events.append("pre_send")
        if self.expire_on == "pre_send":
            self.clock[0] += timedelta(minutes=2)
        return SimpleNamespace(
            verify=lambda *_args, **_kw: None,
            hh_resume_id="synthetic-hh-resume", family_fingerprint=FAMILY,
            cover_text=COVER, cover_sha256="sha256:" + "f" * 64,
            master_hash=MASTER, full_visible_hash=FULL,
        )

    def allocate_submission_id(self, target):
        return "SUB-0099"

    def freeze_v2(self, target, proof, submission_id):
        return REF

    def resolve_v2(self, ref, opp, sub):
        return {"opportunity_id": opp, "submission_id": sub,
                "vacancy_id": TARGET.vacancy_id,
                "full_visible_hash": FULL, "content_sha256": "e" * 64,
                "master_hash": MASTER, "source_fork_fingerprint": FAMILY}

    def bind_exact(self, target, proof, sub):
        return BoundProof(
            hh_resume_id=proof.hh_resume_id,
            family_fingerprint=FAMILY,
            cover_sha256=proof.cover_sha256,
            state="TARGET_BOUND_EXACT", cover_state="BOUND_EXACT",
            submit_controls=1,
        )

    def persist_intent_once(self, target, sub, ref):
        self.events.append("durable_intent")
        self.intent_calls += 1
        if self.expire_on == "durable_intent":
            self.clock[0] += timedelta(minutes=2)

    def submit_once(self, target, sub, ref, cover):
        self.events.append("HH_SUBMIT")
        self.hh_calls += 1
        if self.expire_on == "HH_SUBMIT":
            self.clock[0] += timedelta(minutes=2)
            return SendResult("SUBMITTED_CONFIRMED", True, True)
        return SendResult("NOT_SUBMITTED_CONFIRMED", True, False)

    def append_confirmed_log(self, target, sub, ref, cover):
        self.events.append("APPLOG_APPEND")

    def readback_log(self, target, sub, ref, cover):
        self.events.append("APPLOG_READBACK")
        return True

    def mark_sent_pipeline(self, target, at):
        self.events.append("PIPELINE_WRITE")

    def readback_pipeline(self, target, at):
        self.events.append("PIPELINE_READBACK")
        return True


def _exercise(*, expire_on: str | None = None, revoke_on: str | None = None):
    clock = [datetime(2026, 10, 13, 10, tzinfo=timezone.utc)]
    record = SendAuthority(
        targets=(TARGET,), presented_at=(clock[0]-timedelta(minutes=2)).isoformat(),
        approved_at=(clock[0]-timedelta(minutes=1)).isoformat(),
        expires_at=(clock[0]+timedelta(minutes=1)).isoformat(),
        source="WINDOWS_INTERACTIVE_USER_CLICK", intent="IRREVERSIBLE_HH_SUBMIT",
        max_sends=1,
    )
    backend = SyntheticBackend(clock, expire_on=expire_on)

    def decision(candidate):
        if candidate is not record:
            return False
        if revoke_on is not None and revoke_on in backend.events:
            return False
        return True

    result = submit_authorized(
        (TARGET.opportunity_id,), authority=record,
        trusted_user_decision=decision, backend=backend,
        now=lambda: clock[0], sleep=lambda _: None,
    )
    return backend, result


def test_fresh_consent_allows_only_one_consume_and_synthetic_negative():
    backend, report = _exercise()
    assert report["submit_attempts"] == 1
    assert report["submitted_confirmed"] == 0
    assert backend.intent_calls == backend.hh_calls == 1


def test_expired_during_preparation_never_creates_intent_or_clicks():
    backend, report = _exercise(expire_on="pre_send")
    assert report["status"] == "STOPPED_SAFE"
    assert "AUTH_EXPIRED_OR_NOT_AFTER_PRESENTATION" in report["systemic_stop"]
    assert backend.intent_calls == backend.hh_calls == 0


def test_revoked_during_preparation_never_creates_intent_or_clicks():
    backend, report = _exercise(revoke_on="pre_send")
    assert report["status"] == "STOPPED_SAFE"
    assert report["systemic_stop"] == "EXPLICIT_USER_SEND_AUTHORITY_UNVERIFIED"
    assert backend.intent_calls == backend.hh_calls == 0


def test_expired_after_durable_intent_consumes_attempt_but_does_not_click():
    backend, report = _exercise(expire_on="durable_intent")
    assert report["status"] == "STOPPED_SAFE"
    assert report["submit_attempts"] == 1
    assert backend.intent_calls == 1
    assert backend.hh_calls == 0
    assert report["items"][0]["irreversible_attempt"] is True


def test_revoked_after_durable_intent_does_not_click_or_retry():
    backend, report = _exercise(revoke_on="durable_intent")
    assert report["status"] == "STOPPED_SAFE"
    assert report["submit_attempts"] == 1
    assert backend.intent_calls == 1
    assert backend.hh_calls == 0


def test_consent_expiry_after_realistic_confirmed_click_does_not_orphan_log():
    # Once an approved click has succeeded, factual reconciliation should
    # continue even if the permission to make *another* click has expired.
    backend, report = _exercise(expire_on="HH_SUBMIT")
    assert report["status"] == "PASS"
    assert report["submitted_confirmed"] == 1
    assert backend.intent_calls == backend.hh_calls == 1
    assert backend.events[-4:] == [
        "APPLOG_APPEND", "APPLOG_READBACK", "PIPELINE_WRITE", "PIPELINE_READBACK",
    ]
