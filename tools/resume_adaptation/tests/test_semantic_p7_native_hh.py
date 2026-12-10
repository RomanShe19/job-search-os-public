"""Synthetic native HH P7 one-shot tests; no Chromium or actual submit."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from resume_adaptation.semantic_authorized_submit import ApprovedTarget, P7Stop
from resume_adaptation.hh_application_surface import HHApplicationSurfaceError
from resume_adaptation.semantic_p7_native_hh import NativeP7HH
from resume_adaptation import semantic_p7_local_single_send as single

TARGET = ApprovedTarget("OPP-0064", "134674373", "Полилог, КГ", "Руководитель проектов (ИТ)")
RESUME = "3fbdc248ff1139aefa0039ed1f6e733162764b"
SUB = "SUB-0022"
COVER = "Здравствуйте!\n\nТестовый текст.\n\nС уважением."
REF = "resume-snapshot:v2:OPP-0064:RSNAP2-" + "a" * 64 + ":sha256:" + "b" * 64


@pytest.fixture
def native(monkeypatch, tmp_path):
    options = {"form": {}, "bound": {}, "result": {}, "calls": [], "closed": 0}

    @contextmanager
    def fake_extension(_root):
        options["calls"].append("extension_enter")
        try:
            yield
        finally:
            options["calls"].append("extension_restore")

    class FakeNativeBrowser:
        def __init__(self, *, timeout_seconds, accepted_target_fingerprint):
            # Native bind includes an independent HH zero-inconsistency witness.
            # Guard the production 90s ceiling; do not revert native behavior.
            assert timeout_seconds == 90
            options["fp"] = accepted_target_fingerprint

        def __enter__(self):
            options["calls"].append("browser_enter")
            return self

        def __exit__(self, *_):
            options["calls"].append("browser_close")
            options["closed"] += 1

        def bind_popup_target(self, *, vacancy_id, target_fingerprint,
                              submission_id, expected_title, cover_text):
            assert vacancy_id == TARGET.vacancy_id
            assert expected_title == "Менеджер IT-проектов"
            assert cover_text == COVER
            if options["form"].get("already_applied") is True:
                raise HHApplicationSurfaceError("APP_ALREADY_APPLIED")
            if options["form"].get("response_allowed") is False:
                raise HHApplicationSurfaceError("APP_RESPONSE_NOT_ALLOWED")
            if options["form"].get("response_impossible") is True:
                raise HHApplicationSurfaceError("APP_RESPONSE_IMPOSSIBLE")
            options["calls"].append("bind")
            defaults = dict(
                state="TARGET_BOUND_EXACT", vacancy_id=vacancy_id,
                bound_resume_id=RESUME, target_fingerprint=target_fingerprint,
                submission_id=submission_id, cover_state="BOUND_EXACT",
                cover_required=True, cover_sha256="sha256:" + hashlib.sha256(
                    COVER.encode("utf-8")
                ).hexdigest(), submit_control_count=1,
            )
            defaults.update(options["bound"])
            return SimpleNamespace(**defaults)

        def submit_once(self, *, url, vacancy_id, target_fingerprint,
                        submission_id, snapshot_reference, cover_text):
            assert url.endswith(vacancy_id)
            assert cover_text == COVER and snapshot_reference == REF
            options["calls"].append("SUBMIT")
            defaults = dict(
                vacancy_id=vacancy_id, target_fingerprint=target_fingerprint,
                submission_id=submission_id, state="SUBMITTED_CONFIRMED",
                dispatch_attempted=True, target_used=True,
            )
            defaults.update(options["result"])
            return SimpleNamespace(**defaults)

    monkeypatch.setattr(
        "resume_adaptation.semantic_p7_native_hh.temporary_exact_extension",
        fake_extension,
    )
    monkeypatch.setattr(
        "resume_adaptation.semantic_p7_native_hh.BrowserNativeApplicationSurface",
        FakeNativeBrowser,
    )
    return tmp_path, options


def _bind(host):
    proof = host.bind_exact(TARGET, hh_resume_id=RESUME, submission_id=SUB,
                            cover=COVER, expected_resume_title="Менеджер IT-проектов")
    assert proof.hh_resume_id == RESUME
    return proof


def test_native_exact_one_shot_dispatch_and_durable_intent(native):
    root, state = native
    with NativeP7HH(root, root / "intents") as host:
        _bind(host)
        host.persist_intent_once(TARGET, SUB, REF)
        persisted = root / "intents" / TARGET.opportunity_id / "dispatch-intent.json"
        assert persisted.exists()
        assert '"irreversible_dispatch_or_unknown_after_crash": true' in persisted.read_text()
        outcome = host.submit_once(TARGET, SUB, REF, COVER)
        assert outcome.state == "SUBMITTED_CONFIRMED"
        assert outcome.dispatch_attempted and outcome.target_used
    assert state["calls"] == [
        "extension_enter", "browser_enter", "bind",
        "SUBMIT", "browser_close", "extension_restore",
    ]


def test_no_submission_without_durable_intent(native):
    root, state = native
    with NativeP7HH(root, root / "intents") as host:
        _bind(host)
        with pytest.raises(P7Stop, match="WITHOUT_DURABLE_EXACT_INTENT"):
            host.submit_once(TARGET, SUB, REF, COVER)
    assert "SUBMIT" not in state["calls"]


@pytest.mark.parametrize("failure", [
    {"already_applied": True}, {"response_allowed": False},
    {"response_impossible": True},
])
def test_popup_server_eligibility_blockers_do_not_dispatch(native, failure):
    root, state = native
    state["form"].update(failure)
    with NativeP7HH(root, root / "intents") as host:
        with pytest.raises(HHApplicationSurfaceError, match="APP_"):
            _bind(host)
    assert "bind" not in state["calls"] and "SUBMIT" not in state["calls"]
    assert "extension_restore" in state["calls"]


@pytest.mark.parametrize("failure", [
    {"bound_resume_id": "wrong"}, {"cover_state": "NOT_BOUND"},
    {"submit_control_count": 2}, {"state": "AMBIGUOUS"},
])
def test_wrong_bind_does_not_dispatch(native, failure):
    root, state = native
    state["bound"].update(failure)
    with NativeP7HH(root, root / "intents") as host:
        with pytest.raises(P7Stop, match="TARGET_COVER_BIND_DRIFT"):
            _bind(host)
    assert "SUBMIT" not in state["calls"]


def test_persistent_intent_prevents_second_dispatch_even_after_restart(native):
    root, state = native
    state_dir = root / "intents"
    with NativeP7HH(root, state_dir) as host:
        _bind(host)
        host.persist_intent_once(TARGET, SUB, REF)
    with NativeP7HH(root, state_dir) as host:
        with pytest.raises(P7Stop, match="PREVIOUS_INTENT_NO_RETRY"):
            _bind(host)
    assert state["calls"].count("bind") == 1
    assert "SUBMIT" not in state["calls"]


@pytest.mark.parametrize("changed", [
    {"vacancy_id": "134674374"}, {"submission_id": "SUB-8888"},
    {"target_fingerprint": "sha256:" + "a" * 64},
])
def test_wrong_reconciliation_identity_fails_closed_after_one_submit(native, changed):
    root, state = native
    state["result"].update(changed)
    with NativeP7HH(root, root / "intents") as host:
        _bind(host)
        host.persist_intent_once(TARGET, SUB, REF)
        with pytest.raises(P7Stop, match="RECONCILIATION_IDENTITY_DRIFT"):
            host.submit_once(TARGET, SUB, REF, COVER)
    assert state["calls"].count("SUBMIT") == 1


def test_ambiguous_reconciliation_consumes_binding_and_intent(native):
    root, state = native
    state["result"].update(state="AMBIGUOUS", target_used=False)
    with NativeP7HH(root, root / "intents") as host:
        _bind(host)
        host.persist_intent_once(TARGET, SUB, REF)
        outcome = host.submit_once(TARGET, SUB, REF, COVER)
        assert outcome.state == "AMBIGUOUS"
        with pytest.raises(P7Stop, match="WITHOUT_DURABLE_EXACT_INTENT"):
            host.submit_once(TARGET, SUB, REF, COVER)
    assert state["calls"].count("SUBMIT") == 1


def test_cross_opp_global_submission_claim_blocks_dispatch(native):
    root, state = native
    claims = root / "intents" / "submission-claims"
    claims.mkdir(parents=True)
    (claims / f"{SUB}.json").write_text("previous or ambiguous SUB-ID")
    with NativeP7HH(root, root / "intents") as host:
        _bind(host)
        with pytest.raises(P7Stop, match="SUBMISSION_ID_ALREADY_CLAIMED"):
            host.persist_intent_once(TARGET, SUB, REF)
    assert "SUBMIT" not in state["calls"]
    assert not (root / "intents" / TARGET.opportunity_id / "dispatch-intent.json").exists()


def test_popup_recovery_requires_three_proven_pre_submit_receipts(monkeypatch, tmp_path):
    required = {
        "opportunity_id": "OPP-0064", "vacancy_id": "134674373",
        "submission_id": "SUB-0022", "status": "STOPPED_BEFORE_SEND",
        "sheet_persistence": "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP",
    }
    cases = [
        ("OPP-0064-pre-dispatch-transport-failure-preserved.json",
         {"error_code": "BrowserSpikeTransportError"}),
        ("OPP-0064-pre-dispatch-snapshot-form-gate-preserved.json",
         {"error_code": "P7Stop", "failure_stage": "SNAPSHOT_FROZEN",
          "snapshot_reference": single._SNAPSHOT_REFERENCE}),
        ("OPP-0064-single-send-result.json",
         {"error_code": "HHApplicationSurfaceError",
          "failure_stage": "NATIVE_FORM_BIND",
          "snapshot_reference": single._SNAPSHOT_REFERENCE}),
    ]
    for name, extras in cases:
        (tmp_path / name).write_text(
            json.dumps({**required, **extras}), encoding="utf-8"
        )
    class FakeStore:
        def __init__(self, path):
            pass
        def resolve(self, reference, **kwargs):
            assert reference == single._SNAPSHOT_REFERENCE
            return SimpleNamespace(vacancy_id="134674373",
                                   full_visible_hash=single._FULL_VISIBLE_HASH)
    monkeypatch.setattr(single, "FullVisibleSubmissionSnapshotStore", FakeStore)
    live = single._recover_three_proven_pre_send_failures(tmp_path)
    assert live.name == "OPP-0064-single-send-result.json"
    assert not live.exists()
    assert (tmp_path / "OPP-0064-pre-dispatch-native-binding-failure-preserved.json").exists()
    with pytest.raises(RuntimeError, match="CONSUMED_OR_INTENT"):
        single._recover_three_proven_pre_send_failures(tmp_path)


def test_popup_recovery_refuses_existing_intent_or_claim(monkeypatch, tmp_path):
    intent = tmp_path / "OPP-0064" / "dispatch-intent.json"
    intent.parent.mkdir()
    intent.write_text("durable", encoding="utf-8")
    with pytest.raises(RuntimeError, match="CONSUMED_OR_INTENT"):
        single._recover_three_proven_pre_send_failures(tmp_path)


def _write_post_intent_unknown_fixtures(tmp_path):
    """Only tests use fabricated local evidence; no HH/UI action."""
    state = tmp_path / "state"
    state.mkdir()
    receipt = {
        "opportunity_id": "OPP-0064", "vacancy_id": "134674373",
        "submission_id": "SUB-0022", "status": "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY",
        "failure_stage": "INTENT_DURABLE", "error_code": "HHApplicationSurfaceError",
        "hh_error_code": "APP_POPUP_MODAL_NOT_UNIQUE",
        "snapshot_reference": single._SNAPSHOT_REFERENCE,
    }
    intent = {
        "opportunity_id": "OPP-0064", "vacancy_id": "134674373",
        "submission_id": "SUB-0022", "snapshot_reference": single._SNAPSHOT_REFERENCE,
        "hh_resume_fingerprint": single._FINGERPRINT,
        "cover_sha256": single._COVER_SHA,
        "irreversible_dispatch_or_unknown_after_crash": True,
    }
    (state / "OPP-0064-single-send-result.json").write_text(
        json.dumps(receipt), encoding="utf-8")
    for name in ["OPP-0064/dispatch-intent.json", "submission-claims/SUB-0022.json"]:
        dest = state / name
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(json.dumps(intent), encoding="utf-8")
    return state


@pytest.mark.parametrize("already,used,expected", [
    (False, (), "HH_NOT_APPLIED_CONFIRMED"),
    (True, (RESUME,), "HH_APPLIED_EXACT_RESUME_CONFIRMED"),
    (True, (), "HH_STATE_AMBIGUOUS_NO_RETRY"),
    (False, (RESUME,), "HH_STATE_AMBIGUOUS_NO_RETRY"),
])
def test_readonly_post_intent_reconciliation_never_submits(
    monkeypatch, tmp_path, capsys, already, used, expected,
):
    state = _write_post_intent_unknown_fixtures(tmp_path)
    installed = tmp_path / "installed"
    installed.mkdir()
    class FakeStore:
        def __init__(self, _path):
            pass
        def resolve(self, ref, **kwargs):
            assert ref == single._SNAPSHOT_REFERENCE
            return SimpleNamespace(
                vacancy_id="134674373", full_visible_hash=single._FULL_VISIBLE_HASH)
    calls = []
    @contextmanager
    def fake_extension(root):
        assert root == installed
        calls.append("extension_enter")
        try:
            yield
        finally:
            calls.append("extension_restore")
    class FakeBrowser:
        def __init__(self, **kwargs):
            assert kwargs["accepted_target_fingerprint"] == single._FINGERPRINT
        def __enter__(self):
            calls.append("browser_enter")
            return self
        def __exit__(self, *_):
            calls.append("browser_close")
        def inspect_form(self, *, url, vacancy_id):
            assert url == "https://hh.ru/applicant/vacancy_response?vacancyId=134674373"
            assert vacancy_id == "134674373"
            calls.append("READ_ONLY_FORM")
            return SimpleNamespace(
                vacancy_id=vacancy_id, vacancy_title="Руководитель проектов (ИТ)",
                already_applied=already, used_server_resume_ids=used,
            )
    monkeypatch.setattr(single, "FullVisibleSubmissionSnapshotStore", FakeStore)
    monkeypatch.setattr(single, "temporary_exact_extension", fake_extension)
    monkeypatch.setattr(single, "BrowserNativeApplicationSurface", FakeBrowser)
    rc = single._reconcile_existing_intent_read_only(installed, state)
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == expected
    assert result["application_submits"] == 0
    assert result["applicationlog_appends"] == 0
    assert result["pipeline_writes"] == 0
    assert calls == [
        "extension_enter", "browser_enter", "READ_ONLY_FORM",
        "browser_close", "extension_restore"]
    assert (state / "OPP-0064/dispatch-intent.json").exists()
    assert (state / "submission-claims/SUB-0022.json").exists()
    assert rc == (0 if "CONFIRMED" in expected else 4)


def test_readonly_reconciliation_refuses_altered_intent_without_chrome(monkeypatch, tmp_path):
    state = _write_post_intent_unknown_fixtures(tmp_path)
    installed = tmp_path / "installed"
    installed.mkdir()
    claim = state / "submission-claims/SUB-0022.json"
    material = json.loads(claim.read_text(encoding="utf-8"))
    material["submission_id"] = "SUB-9999"
    claim.write_text(json.dumps(material), encoding="utf-8")
    monkeypatch.setattr(single, "temporary_exact_extension",
                        lambda *_args: pytest.fail("must not open browser"))
    with pytest.raises(RuntimeError, match="RECONCILIATION_INTENT_RECEIPT_IDENTITY_MISMATCH"):
        single._reconcile_existing_intent_read_only(installed, state)
