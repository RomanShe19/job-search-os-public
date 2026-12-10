"""P7 negative/synthetic transaction checks. Never proof of an HH send."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from resume_adaptation import semantic_authorized_submit as p7

NOW = datetime(2026, 10, 11, 16, 30, tzinfo=timezone.utc)
PAYLOAD = {"schema_version": 2, "experience": ["synthetic"]}
SHA = "sha256:" + hashlib.sha256(json.dumps(
    PAYLOAD, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
).encode("utf-8")).hexdigest()
MASTER_SHA = "sha256:" + "d" * 64
FAMILY_SHA = "sha256:" + "e" * 64
COVER = "Здравствуйте!\n\nПроектный опыт подтверждён.\n\nБуду рад обсудить мой опыт и ваши задачи на интервью."


def target(n=64):
    return p7.ApprovedTarget(f"OPP-{n:04d}", str(134674373 + n - 64),
                             "Полилог, КГ", "Руководитель проектов (ИТ)")


def authority(targets=None, **changes):
    targets = tuple(targets or [target()])
    val = p7.SendAuthority(
        targets=targets,
        presented_at=(NOW - timedelta(minutes=8)).isoformat(),
        approved_at=(NOW - timedelta(minutes=7)).isoformat(),
        expires_at=(NOW + timedelta(hours=1)).isoformat(),
        source="USER_CHAT_EXACT_P7_ALLOWLIST_APPROVAL",
        intent="IRREVERSIBLE_HH_SUBMIT",
        max_sends=len(targets),
    )
    return replace(val, **changes)


def proof(t=None):
    t = t or target()
    return p7.PreSendProof(
        opportunity_id=t.opportunity_id, vacancy_id=t.vacancy_id,
        company=t.company, vacancy_title=t.vacancy_title,
        q_value="Готова", q_formula="=IF(...)", checked_at=NOW.isoformat(),
        current_live=True, response_allowed=True, already_applied=False,
        unanswered_required=(), supported_central=True,
        hh_resume_id="3fbdc248ff1139aefa0039ed1f6e733162764b",
        family_id="it_project_delivery", family_frozen_or_reserved=True,
        immutable_id_verified=True, master_protected_parity=True,
        full_visible_hash=SHA, master_hash=MASTER_SHA,
        family_fingerprint=FAMILY_SHA, cover_text=COVER,
        cover_sha256="sha256:" + hashlib.sha256(COVER.encode()).hexdigest(),
        editorial_review={"decision": "PASS"},
        full_visible_payload=PAYLOAD,
    )


class Backend:
    def __init__(self):
        self.calls = []
        self.row_stage = "К отклику"
        self.submitted_before = False
        self.proof_change = {}
        self.result = p7.SendResult("SUBMITTED_CONFIRMED", True, True)
        self.snapshot_version = 2
        self.bound_change = {}
        self.fail_stage = None
        self.log_ok = True
        self.pipeline_ok = True

    def current_pipeline(self, opp):
        self.calls.append("pipeline")
        return [{"opportunity_id": opp, "vacancy_id": target(int(opp[-4:])).vacancy_id,
                 "company": "Полилог, КГ", "title": "Руководитель проектов (ИТ)",
                 "stage": self.row_stage, "sent_date": ""}]

    def applicationlog_contains(self, opp):
        self.calls.append("log_contains")
        return self.submitted_before

    def pre_send(self, t):
        self.calls.append("pre_send")
        return replace(proof(t), **self.proof_change)

    def allocate_submission_id(self, t):
        self.calls.append("allocate")
        return "SUB-" + t.opportunity_id[-4:]

    def freeze_v2(self, t, p, sub):
        self.calls.append("freeze")
        return f"resume-snapshot:v{self.snapshot_version}:{t.opportunity_id}:RSNAP2-{'b' * 64}:{SHA}"

    def resolve_v2(self, ref, opp, sub):
        self.calls.append("resolve")
        return {"opportunity_id": opp, "submission_id": sub,
                "vacancy_id": target(int(opp[-4:])).vacancy_id,
                "full_visible_hash": SHA, "content_sha256": SHA.removeprefix("sha256:"),
                "master_hash": MASTER_SHA, "source_fork_fingerprint": FAMILY_SHA}

    def bind_exact(self, t, p, sub):
        self.calls.append("bind")
        values = {"hh_resume_id": p.hh_resume_id,
                  "family_fingerprint": p.family_fingerprint,
                  "cover_sha256": p.cover_sha256,
                  "state": "TARGET_BOUND_EXACT", "cover_state": "BOUND_EXACT",
                  "submit_controls": 1}
        values.update(self.bound_change)
        return p7.BoundProof(**values)

    def persist_intent_once(self, t, sub, ref):
        self.calls.append("intent")
        if self.fail_stage == "intent":
            raise RuntimeError("disk failure")

    def submit_once(self, t, sub, ref, cover):
        self.calls.append("submit")
        if self.fail_stage == "submit":
            raise TimeoutError("uncertain")
        return self.result

    def append_confirmed_log(self, t, sub, ref, cover):
        self.calls.append("append")
        if self.fail_stage == "append":
            raise RuntimeError("sheet result ambiguous")

    def readback_log(self, t, sub, ref, cover):
        self.calls.append("read_log")
        return self.log_ok

    def mark_sent_pipeline(self, t, date):
        self.calls.append("mark_sent")

    def readback_pipeline(self, t, date):
        self.calls.append("read_pipeline")
        return self.pipeline_ok


@pytest.fixture(autouse=True)
def validated_editorial(monkeypatch):
    # Real editorial/format behavior is tested separately by its owner.
    monkeypatch.setattr(p7, "validate_cover_format", lambda txt: txt)
    monkeypatch.setattr(p7, "verify_editorial_review", lambda **kwargs: None)


def run(b=None, a=None, targets=None, trusted=lambda record: True, sleeps=None):
    b = b or Backend()
    a = a or authority()
    scopes = tuple(t.opportunity_id for t in (targets or a.targets))
    return p7.submit_authorized(scopes, authority=a, trusted_user_decision=trusted,
                                backend=b, now=lambda: NOW,
                                sleep=(sleeps or (lambda seconds: None)))


def test_missing_authority_never_uses_backend():
    b = Backend()
    out = p7.submit_authorized(("OPP-0064",), authority=None,
        trusted_user_decision=None, backend=b, now=lambda: NOW)
    assert out["status"] == "AUTHORIZATION_PENDING"
    assert out["submit_attempts"] == 0 and b.calls == []


@pytest.mark.parametrize("change", [
    {"intent": "PREPARE_ONLY"}, {"source": "ISSUE_141_CREATED"},
    {"source": "P7_ENTRY_APPROVED"}, {"superseded": True},
    {"expires_at": (NOW - timedelta(seconds=1)).isoformat()},
    {"approved_at": (NOW - timedelta(minutes=9)).isoformat()},
    {"max_sends": 0}, {"max_sends": True},
])
def test_non_send_generic_old_or_invalid_authority_refused_before_reads(change):
    b = Backend()
    with pytest.raises(p7.P7Stop):
        run(b=b, a=authority(**change))
    assert b.calls == []


def test_no_independent_host_attestation_refuses_any_packet():
    b = Backend()
    with pytest.raises(p7.P7Stop, match="USER_SEND_AUTHORITY_UNVERIFIED"):
        run(b=b, trusted=None)
    assert b.calls == []


def test_changed_opp_allowlist_or_vacancy_collision_refused():
    b = Backend()
    with pytest.raises(p7.P7Stop, match="ORDER_OR_SCOPE"):
        run(b=b, targets=[target(65)])
    assert b.calls == []
    conflict = replace(target(65), vacancy_id=target().vacancy_id)
    with pytest.raises(p7.P7Stop, match="VACANCY_CROSS_OPP"):
        run(b=b, a=authority([target(), conflict]))
    assert b.calls == []


@pytest.mark.parametrize("stage", ["Отклик отправлен", "HR-интервью"])
def test_history_pipeline_skips_without_hh_dispatch(stage):
    b = Backend()
    b.row_stage = stage
    out = run(b=b)
    assert out["items"][0]["status"] == "SKIPPED"
    assert "pre_send" not in b.calls and "submit" not in b.calls


def test_applicationlog_duplicate_skipped():
    b = Backend()
    b.submitted_before = True
    out = run(b=b)
    assert out["items"][0]["status"] == "SKIPPED"
    assert "submit" not in b.calls


@pytest.mark.parametrize("change", [
    {"vacancy_id": "999999999"},
    {"q_value": "Не готова"},
    {"current_live": False},
    {"already_applied": True},
    {"unanswered_required": ("salary",)},
    {"supported_central": False},
    {"checked_at": (NOW - timedelta(hours=2)).isoformat()},
    {"family_frozen_or_reserved": False},
    {"immutable_id_verified": False},
    {"master_protected_parity": False},
    {"cover_sha256": SHA},
    {"current_live": "false"},
    {"response_allowed": "false"},
    {"already_applied": None},
    {"immutable_id_verified": "true"},
    {"master_protected_parity": "true"},
    {"q_formula": "=1"},
])
def test_pre_send_negative_cases_do_not_dispatch(change):
    b = Backend()
    b.proof_change = change
    out = run(b=b)
    assert out["submit_attempts"] == 0 and "submit" not in b.calls
    assert out["items"][0]["status"] in {"BLOCKED_ITEM_LOCAL", "STOPPED_SYSTEMIC"}


def test_v1_snapshot_is_forbidden():
    b = Backend()
    b.snapshot_version = 1
    out = run(b=b)
    assert out["status"] == "STOPPED_SAFE"
    assert "submit" not in b.calls


@pytest.mark.parametrize("change", [
    {"hh_resume_id": "different-resume"},
    {"cover_sha256": SHA}, {"cover_state": "MISSING"},
    {"submit_controls": 2},
])
def test_wrong_selector_or_cover_never_dispatches(change):
    b = Backend()
    b.bound_change = change
    out = run(b=b)
    assert out["status"] == "STOPPED_SAFE"
    assert "intent" not in b.calls and "submit" not in b.calls


def test_submit_is_once_and_log_precedes_pipeline():
    b = Backend()
    out = run(b=b)
    assert out["submit_attempts"] == 1 and out["submitted_confirmed"] == 1
    assert out["production_verified"] is False
    assert b.calls.count("submit") == 1
    assert b.calls.index("intent") < b.calls.index("submit")
    assert b.calls.index("submit") < b.calls.index("append")
    assert b.calls.index("append") < b.calls.index("read_log")
    assert b.calls.index("read_log") < b.calls.index("mark_sent")


@pytest.mark.parametrize("result", [
    p7.SendResult("NOT_SUBMITTED_CONFIRMED", True, False),
    p7.SendResult("SUBMISSION_STATE_AMBIGUOUS", True, False),
    p7.SendResult("SUBMITTED_CONFIRMED", True, False),
])
def test_uncertain_or_unconfirmed_never_writes_log_or_pipeline(result):
    b = Backend()
    b.result = result
    out = run(b=b)
    assert out["submit_attempts"] == 1
    assert out["submitted_confirmed"] == 0
    assert b.calls.count("submit") == 1
    assert "append" not in b.calls and "mark_sent" not in b.calls


@pytest.mark.parametrize("failure", ["intent", "submit", "append"])
def test_systemic_failure_stops_without_retry(failure):
    b = Backend()
    b.fail_stage = failure
    out = run(b=b)
    assert out["status"] == "STOPPED_SAFE"
    assert b.calls.count("submit") <= 1
    assert "mark_sent" not in b.calls


@pytest.mark.parametrize("field", ["log_ok", "pipeline_ok"])
def test_persistence_readback_failure_stops(field):
    b = Backend()
    setattr(b, field, False)
    out = run(b=b)
    assert out["status"] == "STOPPED_SAFE"
    assert out["submit_attempts"] == 1
    assert out["submitted_confirmed"] == 1
    assert out["items"][0]["hh_submission_confirmed"] is True
    assert out["items"][0]["status"] == "STOPPED_SYSTEMIC"
    assert b.calls.count("submit") == 1


def test_two_confirmed_sends_are_serial_with_five_second_gap():
    b = Backend()
    ts = [target(), target(65)]
    pauses = []
    out = run(b=b, a=authority(ts), sleeps=pauses.append)
    assert out["submitted_confirmed"] == 2
    assert b.calls.count("submit") == 2
    assert pauses == [5.0]


def test_one_item_local_block_does_not_expand_or_stop_next():
    b = Backend()
    ts = [target(), target(65)]
    original = b.pre_send
    def pre(t):
        value = original(t)
        return replace(value, current_live=False) if t.opportunity_id == "OPP-0064" else value
    b.pre_send = pre
    out = run(b=b, a=authority(ts))
    assert [x["status"] for x in out["items"]] == [
        "BLOCKED_ITEM_LOCAL", "SUBMITTED_CONFIRMED"]
    assert b.calls.count("submit") == 1


def test_semantic_family_never_requires_exact_vacancy_title():
    b = Backend()
    out = run(b=b)
    assert out["submitted_confirmed"] == 1
    # The stable family is 'it_project_delivery' independently of JD title.
    assert proof().family_id == "it_project_delivery"
