from __future__ import annotations
import json
from pathlib import Path

import pytest

from resume_adaptation import issue135_opp0065_authorized_submit as s
from resume_adaptation.batch_execution import BatchSystemicStop


def test_scope_is_single_explicitly_authorized_opp():
    assert s.OPP=="OPP-0065" and s.VAC=="135891040"
    assert s.SUB=="SUB-0021"
    assert s.FP.startswith("sha256:") and s.FP!=s.CANONICAL_FINGERPRINT
    assert s.AUTH=="USER_AUTHORIZED_SUBMIT_EXACT_OPP0065_2026-10-08"


def test_one_shot_durable_marker_refuses_to_retry_without_any_runtime(
    tmp_path:Path, monkeypatch
):
    monkeypatch.setattr(s,"STATE",tmp_path)
    (tmp_path/"preflight.json").write_text(json.dumps({
        "opportunity_id":s.OPP,
        "submission_id":s.SUB,
        "resume_version":"resume-snapshot:v2:OPP-0065:RSNAP2-"+("0"*64)+":sha256:"+("0"*64)
    }),encoding="utf8")
    (tmp_path/"dispatch-intent.json").write_text('{"dispatched_or_unknown_if_process_stops":true}')
    class BrowserMustNotRun:
        def __init__(self,*args,**kwargs):
            raise AssertionError("REPEATED_SUBMIT_MUST_NOT_CONTACT_HH")
    monkeypatch.setattr(s,"BrowserNativeApplicationSurface",BrowserMustNotRun)
    with pytest.raises(BatchSystemicStop,match="ALREADY_ATTEMPTED"):
        s.dispatch(authority=s.AUTH,sheet_verified=True,app_log_verified=True)


@pytest.mark.parametrize("bad_auth,sheet,app_log",[
    ("INVALID",True,True),
    (s.AUTH,False,True),
    (s.AUTH,True,False),
])
def test_send_requires_all_three_exact_authority_gates(tmp_path,monkeypatch,bad_auth,sheet,app_log):
    monkeypatch.setattr(s,"STATE",tmp_path)
    with pytest.raises(BatchSystemicStop,match="EXACT_USER_SEND_AUTH"):
        s.dispatch(authority=bad_auth,sheet_verified=sheet,app_log_verified=app_log)


def test_snapshot_is_v2_and_not_canonical_base():
    from jobsync_quality.full_visible_submission_snapshot import FullVisibleSubmissionSnapshotStore
    assert FullVisibleSubmissionSnapshotStore is not None
    assert s.FP!=s.CANONICAL_FINGERPRINT
