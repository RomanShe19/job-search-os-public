"""No actual Windows dialog, HH, or Sheets writes are made by these tests."""
from datetime import datetime, timedelta, timezone

import pytest

from resume_adaptation import semantic_p7_windows_consent as consent
from resume_adaptation.semantic_authorized_submit import ApprovedTarget, P7Stop

TARGET = ApprovedTarget("OPP-0099", "134567890", "Synthetic Company", "Synthetic Role")


def test_default_non_windows_denied(monkeypatch):
    monkeypatch.setattr(consent.sys, "platform", "linux")
    with pytest.raises(P7Stop, match="WINDOWS_INTERACTIVE_SESSION_REQUIRED"):
        with consent.windows_send_authority((TARGET,), 1):
            pytest.fail("Should deny before displaying any approval")


def test_explicit_click_binds_exact_object_scope_session_and_lifetime(monkeypatch):
    session = ["test-user", 5]
    clock = [datetime(2026, 10, 13, 8, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(consent, "_interactive_windows_session", lambda: tuple(session))
    monkeypatch.setattr(consent, "_utc_now", lambda: clock[0])

    def click(targets, max_sends):
        assert targets == (TARGET,) and max_sends == 1
        clock[0] += timedelta(seconds=2)
        return True
    monkeypatch.setattr(consent, "_show_approval_dialog", click)
    decision_saved = None
    with consent.windows_send_authority((TARGET,), 1) as approved:
        assert approved is not None
        authority, decision = approved
        decision_saved = decision
        assert decision(authority) is True
        from dataclasses import replace
        assert decision(replace(authority)) is False  # no forged equivalent record
        assert authority.targets == (TARGET,)
        assert authority.max_sends == 1
        assert authority.source == "WINDOWS_INTERACTIVE_USER_CLICK"
        authority.verify((TARGET.opportunity_id,), trusted_user_decision=decision,
                         now=clock[0])
        session[1] = 9
        assert decision(authority) is False  # OS session changed
        session[1] = 5
        clock[0] += timedelta(minutes=16)
        assert decision(authority) is False  # expired
    assert decision_saved(authority) is False  # revoked at context exit


def test_cancel_has_no_authority(monkeypatch):
    monkeypatch.setattr(consent, "_interactive_windows_session", lambda: ("user", 1))
    monkeypatch.setattr(consent, "_show_approval_dialog", lambda *_: False)
    with consent.windows_send_authority((TARGET,), 1) as approved:
        assert approved is None


@pytest.mark.parametrize("targets,max_sends", [
    ((), 1), ((TARGET,), 0), ((TARGET,), 2), ((TARGET, TARGET), 2),
    ((TARGET, ApprovedTarget("OPP-0100", TARGET.vacancy_id, "X", "Y")), 2),
])
def test_invalid_scope_rejected_before_dialog(monkeypatch, targets, max_sends):
    monkeypatch.setattr(consent, "_interactive_windows_session",
                        lambda: pytest.fail("session must not be read"))
    with pytest.raises(P7Stop):
        with consent.windows_send_authority(targets, max_sends):
            pytest.fail("no authority on bad scope")


def test_session_switch_between_display_and_click_refused(monkeypatch):
    sessions = iter([("user", 1), ("user", 2)])
    clock = [datetime(2026, 10, 13, 8, tzinfo=timezone.utc)]
    monkeypatch.setattr(consent, "_interactive_windows_session", lambda: next(sessions))
    monkeypatch.setattr(consent, "_utc_now", lambda: clock[0])
    def click(*_):
        clock[0] += timedelta(seconds=1)
        return True
    monkeypatch.setattr(consent, "_show_approval_dialog", click)
    with pytest.raises(P7Stop, match="SESSION_OR_TIME_DRIFT"):
        with consent.windows_send_authority((TARGET,), 1):
            pytest.fail("no authority after session change")


def test_interactive_entrypoint_never_launches_after_cancel(monkeypatch):
    monkeypatch.setattr(consent, "_interactive_windows_session", lambda: ("user", 1))
    monkeypatch.setattr(consent, "_show_approval_dialog", lambda *_: False)
    result = consent.run_windows_interactive_p7(
        packet={"items": {TARGET.opportunity_id: {}}},
        port=None, installed_root=None, state_root=None, targets=(TARGET,), max_sends=1,
    )
    assert result["status"] == "AUTHORIZATION_PENDING"
    assert result["submit_attempts"] == 0


def test_packet_scope_rejected_before_any_dialog(monkeypatch):
    monkeypatch.setattr(consent, "_show_approval_dialog",
                        lambda *_: pytest.fail("scope check must precede display"))
    with pytest.raises(P7Stop, match="PACKET_NOT_EXACT"):
        consent.run_windows_interactive_p7(
            packet={"items": {}}, port=None, installed_root=None,
            state_root=None, targets=(TARGET,), max_sends=1,
        )


def test_interactive_entrypoint_passes_only_host_owned_decision(monkeypatch):
    from resume_adaptation import semantic_p7_connected_backend as backend
    clock = [datetime(2026, 10, 13, 8, tzinfo=timezone.utc)]
    monkeypatch.setattr(consent, "_interactive_windows_session", lambda: ("user", 1))
    monkeypatch.setattr(consent, "_utc_now", lambda: clock[0])

    def approve(*_):
        clock[0] += timedelta(seconds=2)
        return True

    monkeypatch.setattr(consent, "_show_approval_dialog", approve)
    seen = {}

    def fake_run(**kwargs):
        record = kwargs["authority"]
        assert record.targets == (TARGET,)
        assert kwargs["trusted_user_decision"](record) is True
        seen["decision"] = kwargs["trusted_user_decision"]
        seen["record"] = record
        return {"status": "SIMULATED_ONLY"}

    monkeypatch.setattr(backend, "run_trusted_p7", fake_run)
    result = consent.run_windows_interactive_p7(
        packet={"items": {TARGET.opportunity_id: {}}},
        port=None, installed_root=None, state_root=None, targets=(TARGET,), max_sends=1,
    )
    assert result["status"] == "SIMULATED_ONLY"
    assert seen["decision"](seen["record"]) is False  # revoked after return
