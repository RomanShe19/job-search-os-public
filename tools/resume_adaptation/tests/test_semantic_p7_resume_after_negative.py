"""Offline tests for new one-shot after authenticated HH-negative. No HH sends."""
from __future__ import annotations

from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from resume_adaptation import semantic_p7_resume_after_negative as resumed


def _old_history(tmp_path):
    root = tmp_path / "old-state"
    root.mkdir()
    old = {
        "opportunity_id": "OPP-0064", "vacancy_id": "134674373",
        "submission_id": "SUB-0022",
        "status": "UNKNOWN_AFTER_DURABLE_INTENT_NO_RETRY",
        "failure_stage": "INTENT_DURABLE",
        "error_code": "HHApplicationSurfaceError",
        "hh_error_code": "APP_POPUP_MODAL_NOT_UNIQUE",
        "snapshot_reference": resumed.single._SNAPSHOT_REFERENCE,
        "sheet_persistence": "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP",
    }
    intent = {
        "opportunity_id": "OPP-0064", "vacancy_id": "134674373",
        "submission_id": "SUB-0022",
        "snapshot_reference": resumed.single._SNAPSHOT_REFERENCE,
        "hh_resume_fingerprint": resumed.single._FINGERPRINT,
        "cover_sha256": resumed.single._COVER_SHA,
        "irreversible_dispatch_or_unknown_after_crash": True,
    }
    old_receipt = root / "OPP-0064-single-send-result.json"
    old_receipt.write_text(json.dumps(old), encoding="utf-8")
    for filename in ("OPP-0064/dispatch-intent.json", "submission-claims/SUB-0022.json"):
        p = root / filename
        p.parent.mkdir(exist_ok=True)
        p.write_text(json.dumps(intent), encoding="utf-8")
    return root


def test_consumed_old_intent_immutable_and_new_sub_id_distinct(monkeypatch, tmp_path):
    root = _old_history(tmp_path)
    original = (root / "OPP-0064/dispatch-intent.json").read_bytes()
    class FakeStore:
        def __init__(self, _path):
            pass
        def resolve(self, reference, **kwargs):
            assert reference == resumed.single._SNAPSHOT_REFERENCE
            assert kwargs["expected_submission_id"] == "SUB-0022"
            return SimpleNamespace(
                vacancy_id="134674373",
                source_fork_fingerprint=resumed.single._FINGERPRINT,
                full_visible_hash=resumed.single._FULL_VISIBLE_HASH,
            )
    monkeypatch.setattr(resumed, "FullVisibleSubmissionSnapshotStore", FakeStore)
    resumed._old_consumed_proof(root)
    new_root, receipt, claim = resumed._new_attempt_paths(root)
    assert str(new_root).endswith("attempts/SUB-0023") or str(new_root).endswith(
        "attempts\\SUB-0023")
    assert not receipt.exists() and not claim.exists()
    assert (root / "OPP-0064/dispatch-intent.json").read_bytes() == original


@pytest.mark.parametrize("alter", [
    ("status", "SUBMITTED_CONFIRMED"),
    ("hh_error_code", "APP_EXTENSION_FAILED"),
    ("snapshot_reference", "resume-snapshot:v2:OTHER"),
])
def test_consumed_old_intent_rejects_wrong_evidence(monkeypatch, tmp_path, alter):
    root = _old_history(tmp_path)
    receipt = root / "OPP-0064-single-send-result.json"
    obj = json.loads(receipt.read_text(encoding="utf-8"))
    obj[alter[0]] = alter[1]
    receipt.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(RuntimeError, match="PRIOR_CONSUMED_INTENT_EVIDENCE_MISMATCH"):
        resumed._old_consumed_proof(root)


def test_new_global_claim_blocks_repeat(tmp_path):
    root = _old_history(tmp_path)
    attempt, receipt, claim = resumed._new_attempt_paths(root)
    resumed._claim_new_submission(claim, "resume-snapshot:v2:OPP-0064:RSNAP2-" +
                                   "a" * 64 + ":sha256:" + "b" * 64)
    assert claim.exists() and not attempt.exists()
    assert (root / "submission-claims/SUB-0022.json").exists()
    with pytest.raises(RuntimeError, match="NEW_ATTEMPT_ALREADY_EXISTS_NO_RETRY"):
        resumed._new_attempt_paths(root)


@pytest.mark.parametrize("applied,used,allowed,expected_failure", [
    (False, (), True, None),
    (True, (), True, "CURRENT_AUTHENTICATED_HH_NEGATIVE_OR_TARGET_UNPROVEN"),
    (False, ("3fbdc248ff1139aefa0039ed1f6e733162764b",), True,
     "CURRENT_AUTHENTICATED_HH_NEGATIVE_OR_TARGET_UNPROVEN"),
    (False, (), False, "CURRENT_AUTHENTICATED_HH_NEGATIVE_OR_TARGET_UNPROVEN"),
])
def test_hh_negative_fresh_gate_no_click(
    monkeypatch, tmp_path, applied, used, allowed, expected_failure,
):
    observed_calls = []
    @contextmanager
    def fake_sync(_root):
        observed_calls.append("sync")
        try:
            yield
        finally:
            observed_calls.append("restore")

    class FakeBrowser:
        def __init__(self, **kwargs):
            assert kwargs["accepted_target_fingerprint"] == resumed.single._FINGERPRINT
        def __enter__(self):
            observed_calls.append("open")
            return self
        def __exit__(self, *_):
            observed_calls.append("close")
        def inspect_form(self, *, url, vacancy_id):
            assert vacancy_id == "134674373"
            assert url.endswith("vacancyId=134674373")
            observed_calls.append("GET_ONLY")
            return SimpleNamespace(
                vacancy_id=vacancy_id,
                vacancy_title="Руководитель проектов (ИТ)",
                already_applied=applied,
                used_server_resume_ids=used,
                response_allowed=allowed,
                response_impossible=False,
                resume_inconsistency_count=0,
                server_resume_ids=(resumed.single._RESUME_ID,),
                hidden_server_resume_ids=(),
            )

    monkeypatch.setattr(resumed, "temporary_exact_extension", fake_sync)
    monkeypatch.setattr(resumed, "BrowserNativeApplicationSurface", FakeBrowser)
    if expected_failure:
        with pytest.raises(RuntimeError, match=expected_failure):
            resumed._hh_negative_now(tmp_path)
    else:
        assert resumed._hh_negative_now(tmp_path).endswith("+00:00")
    assert observed_calls == ["sync", "open", "GET_ONLY", "close", "restore"]


def _preclaim_failed_sub0023_history(root):
    failure = {
        "opportunity_id": "OPP-0064", "vacancy_id": "134674373",
        "submission_id": "SUB-0023", "status": "STOPPED_BEFORE_SEND",
        "previous_consumed_submission": "SUB-0022",
        "sheet_persistence": "NOT_STARTED_REQUIRES_CONNECTED_CHATGPT_FOLLOWUP",
        "failure_stage": "NATIVE_BIND",
        "error_class": "HHApplicationSurfaceError",
        "hh_error_code": "APP_RESUME_INCONSISTENCIES_PRESENT",
        "snapshot_reference": "resume-snapshot:v2:OPP-0064:RSNAP2-" +
            "a" * 64 + ":sha256:" + "b" * 64,
    }
    (root / resumed._RECEIPT_NAME).write_text(json.dumps(failure), encoding="utf-8")
    return failure


def test_diagnose_presend_inconsistency_never_calls_submit(monkeypatch, tmp_path, capsys):
    root = _old_history(tmp_path)
    _preclaim_failed_sub0023_history(root)
    class FakeStore:
        def __init__(self, _path):
            pass
        def resolve(self, ref, **kwargs):
            return SimpleNamespace(
                full_visible_hash=resumed.single._FULL_VISIBLE_HASH,
                source_fork_fingerprint=resumed.single._FINGERPRINT,
                vacancy_id=resumed.single._VACANCY,
            )
    calls = []
    class FakeNative:
        def __init__(self, installed, root):
            assert root == tmp_path / "old-state" / "diagnostics" / "SUB-0023"
            calls.append("create")
        def __enter__(self):
            calls.append("enter")
            return self
        def __exit__(self, *_):
            calls.append("close")
        def bind_exact(self, target, **kwargs):
            calls.append("bind_only")
            assert kwargs["submission_id"] == "SUB-0023"
            return SimpleNamespace(
                hh_resume_id=resumed.single._RESUME_ID,
                family_fingerprint=resumed.single._FINGERPRINT,
                cover_sha256=resumed.single._COVER_SHA,
                state="TARGET_BOUND_EXACT",
                cover_state="BOUND_EXACT",
                submit_controls=1,
            )
    monkeypatch.setattr(resumed, "NativeP7HH", FakeNative)
    monkeypatch.setattr(resumed, "FullVisibleSubmissionSnapshotStore", FakeStore)
    assert resumed._diagnose_failed_bind_without_submit(tmp_path, root, "test cover") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "EXACT_TARGET_BINDING_CONFIRMED_NO_SEND"
    assert payload["application_submits"] == 0
    assert calls == ["create", "enter", "bind_only", "close"]
    assert not (root / "submission-claims" / "SUB-0023.json").exists()
    assert (root / resumed._RECEIPT_NAME).exists()


def test_diagnose_presend_inconsistency_block_if_new_id_claimed(monkeypatch, tmp_path):
    root = _old_history(tmp_path)
    _preclaim_failed_sub0023_history(root)
    claim = root / "submission-claims" / "SUB-0023.json"
    claim.write_text("reserved", encoding="utf-8")
    monkeypatch.setattr(resumed, "NativeP7HH",
                        lambda *_args: pytest.fail("diagnostic must not bind"))
    with pytest.raises(RuntimeError, match="DIAGNOSTIC_NEW_SUB_ALREADY_CLAIMED"):
        resumed._diagnose_failed_bind_without_submit(tmp_path, root, "test cover")


def test_safe_shape_probe_exact_presend_no_hh_submit(monkeypatch, tmp_path, capsys):
    root = _old_history(tmp_path)
    _preclaim_failed_sub0023_history(root)
    calls = []

    class FakeStore:
        def __init__(self, _path):
            pass
        def resolve(self, ref, **kwargs):
            assert kwargs["expected_submission_id"] == "SUB-0023"
            return SimpleNamespace(
                full_visible_hash=resumed.single._FULL_VISIBLE_HASH,
                source_fork_fingerprint=resumed.single._FINGERPRINT,
                vacancy_id=resumed.single._VACANCY,
            )

    @contextmanager
    def sync(_root):
        calls.append("SYNC")
        try:
            yield
        finally:
            calls.append("RESTORE")

    class Browser:
        def __init__(self, **kwargs):
            assert kwargs["accepted_target_fingerprint"] == resumed.single._FINGERPRINT
        def __enter__(self):
            calls.append("BROWSER_ENTER")
            return self
        def __exit__(self, *_args):
            calls.append("BROWSER_EXIT")
        def inspect_vacancy_popup(self, *, vacancy_id):
            assert vacancy_id == "134674373"
            calls.append("INSPECT_POPUP_ONLY")
            return SimpleNamespace(inconsistency_shape={
                "schema_version": 1,
                "map_kind": "OBJECT", "resume_key_kind": "ARRAY",
                "map_key_count": 1, "numeric_root_key_count": 0,
            })

    monkeypatch.setattr(resumed, "FullVisibleSubmissionSnapshotStore", FakeStore)
    monkeypatch.setattr(resumed, "temporary_exact_extension", sync)
    monkeypatch.setattr(resumed, "BrowserNativeApplicationSurface", Browser)
    assert resumed._diagnose_inconsistency_shape_no_submit(tmp_path, root) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "HH_INCONSISTENCY_STRUCTURE_OBSERVED_NO_SUBMIT"
    assert data["application_submits"] == 0
    assert data["shape"]["resume_key_kind"] == "ARRAY"
    assert calls == ["SYNC", "BROWSER_ENTER", "INSPECT_POPUP_ONLY", "BROWSER_EXIT", "RESTORE"]
    assert not (root / "submission-claims/SUB-0023.json").exists()
    assert not (root / "attempts/SUB-0023").exists()
    assert (root / resumed._RECEIPT_NAME).exists()


def test_shape_probe_fails_before_browser_if_new_claim_exists(monkeypatch, tmp_path):
    root = _old_history(tmp_path)
    _preclaim_failed_sub0023_history(root)
    claim = root / "submission-claims/SUB-0023.json"
    claim.write_text("claimed", encoding="utf-8")
    monkeypatch.setattr(resumed, "BrowserNativeApplicationSurface",
                        lambda **_kwargs: pytest.fail("unexpected browser"))
    with pytest.raises(RuntimeError, match="SHAPE_PROBE_NEW_SUB_ALREADY_CLAIMED"):
        resumed._diagnose_inconsistency_shape_no_submit(tmp_path, root)


def test_exact_sub0023_preclaim_recovery_preserves_original_receipt(
    monkeypatch, tmp_path,
):
    root = _old_history(tmp_path)
    original = _preclaim_failed_sub0023_history(root)
    original["snapshot_reference"] = resumed._PRECLAIM_SNAPSHOT
    receipt_path = root / resumed._RECEIPT_NAME
    receipt_path.write_text(json.dumps(original), encoding="utf-8")
    frozen_bytes = receipt_path.read_bytes()
    old_intent_bytes = (root / "OPP-0064/dispatch-intent.json").read_bytes()
    class FakeStore:
        def __init__(self, _path):
            pass
        def resolve(self, ref, **kwargs):
            assert ref == resumed._PRECLAIM_SNAPSHOT
            assert kwargs["expected_submission_id"] == "SUB-0023"
            return SimpleNamespace(
                vacancy_id="134674373",
                source_fork_fingerprint=resumed.single._FINGERPRINT,
                full_visible_hash=resumed.single._FULL_VISIBLE_HASH,
            )
    monkeypatch.setattr(resumed, "FullVisibleSubmissionSnapshotStore", FakeStore)
    live, archive = resumed._prove_preclaim_binding_failure(root)
    assert live == receipt_path
    assert not archive.exists()
    live.rename(archive)
    assert archive.read_bytes() == frozen_bytes
    assert (root / "OPP-0064/dispatch-intent.json").read_bytes() == old_intent_bytes
    assert (root / "submission-claims/SUB-0022.json").exists()
    assert not (root / "submission-claims/SUB-0023.json").exists()
    with pytest.raises(RuntimeError, match="PRECLAIM_RECOVERY_CONSUMED"):
        resumed._prove_preclaim_binding_failure(root)


def test_exact_sub0023_preclaim_recovery_refuses_claim_before_snapshot(
    monkeypatch, tmp_path,
):
    root = _old_history(tmp_path)
    claim = root / "submission-claims/SUB-0023.json"
    claim.write_text("no retry", encoding="utf-8")
    monkeypatch.setattr(resumed, "FullVisibleSubmissionSnapshotStore",
                        lambda *_args: pytest.fail("must not resolve after claimed"))
    with pytest.raises(RuntimeError, match="PRECLAIM_RECOVERY_CONSUMED"):
        resumed._prove_preclaim_binding_failure(root)


def test_popup_cover_topology_cli_is_never_a_send(monkeypatch, tmp_path, capsys):
    root = _old_history(tmp_path)
    prior = _preclaim_failed_sub0023_history(root)
    prior["snapshot_reference"] = resumed._PRECLAIM_SNAPSHOT
    (root / resumed._RECEIPT_NAME).write_text(json.dumps(prior), encoding="utf-8")
    calls = []
    class Frozen:
        def __init__(self, _path):
            pass
        def resolve(self, reference, **kwargs):
            assert reference == resumed._PRECLAIM_SNAPSHOT
            assert kwargs["expected_submission_id"] == "SUB-0023"
            return SimpleNamespace(
                vacancy_id=resumed.single._VACANCY,
                source_fork_fingerprint=resumed.single._FINGERPRINT,
                full_visible_hash=resumed.single._FULL_VISIBLE_HASH,
            )
    @contextmanager
    def fake_extension(_root):
        calls.append("sync")
        try:
            yield
        finally:
            calls.append("restore")
    class FakeBrowser:
        def __init__(self, **kwargs):
            assert kwargs["accepted_target_fingerprint"] == resumed.single._FINGERPRINT
        def __enter__(self):
            calls.append("browser_enter")
            return self
        def __exit__(self, *_):
            calls.append("browser_close")
        def inspect_popup_cover_structure(self, *, vacancy_id, target_fingerprint,
                                          expected_title):
            assert vacancy_id == resumed.single._VACANCY
            assert target_fingerprint == resumed.single._FINGERPRINT
            assert expected_title == resumed.single._FAMILY_TITLE
            calls.append("inspect_only")
            return SimpleNamespace(
                state="VACANCY_POPUP_CHOOSER_OBSERVED",
                observation_scope="HH_MAGRITTE_RESUME_CARDS",
                cover_probe={"schema_version":1,
                             "exact_letter_toggle_visible":0,
                             "controls":[]})
    monkeypatch.setattr(resumed, "FullVisibleSubmissionSnapshotStore", Frozen)
    monkeypatch.setattr(resumed, "temporary_exact_extension", fake_extension)
    monkeypatch.setattr(resumed, "BrowserNativeApplicationSurface", FakeBrowser)
    assert resumed._diagnose_popup_cover_topology_no_submit(tmp_path, root) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["mode"] == "HH_POPUP_COVER_TOPOLOGY_NO_SUBMIT"
    assert printed["status"] == "COVER_TOPOLOGY_OBSERVED_NO_SUBMIT"
    assert printed["application_submits"] == 0
    assert printed["applicationlog_appends"] == 0
    assert calls == ["sync", "browser_enter", "inspect_only",
                     "browser_close", "restore"]
    assert not (root / "submission-claims/SUB-0023.json").exists()
    assert not (root / "attempts/SUB-0023").exists()


def test_popup_cover_topology_refuses_claim_without_chrome(monkeypatch, tmp_path):
    root = _old_history(tmp_path)
    prior = _preclaim_failed_sub0023_history(root)
    prior["snapshot_reference"] = resumed._PRECLAIM_SNAPSHOT
    (root / resumed._RECEIPT_NAME).write_text(json.dumps(prior), encoding="utf-8")
    (root / "submission-claims/SUB-0023.json").write_text("claimed", encoding="utf-8")
    monkeypatch.setattr(resumed, "BrowserNativeApplicationSurface",
                        lambda **kwargs: pytest.fail("must not inspect claimed send"))
    with pytest.raises(RuntimeError, match="COVER_TOPOLOGY_SUB_ALREADY_CLAIMED"):
        resumed._diagnose_popup_cover_topology_no_submit(tmp_path, root)
