"""Synthetic Linux host composition; no authenticated services."""
from contextlib import nullcontext
from types import SimpleNamespace
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from hh_retrieval.action3_jd_invalidation import (
    InvalidationStoreError, InvalidatedOpportunityError, record_observation,
)
from resume_adaptation import vps_application_runtime as runtime
from resume_adaptation import semantic_p7_connected_backend as connected
from resume_adaptation import semantic_p7_native_hh as native
from resume_adaptation import semantic_authorized_submit as p7
from resume_adaptation import vps_sheets_oauth_port as oauth
from resume_adaptation.semantic_p7_linux_consent import initialize_replay_store, issue_linux_send_consent
from test_semantic_authorized_submit import Backend, proof, target


@pytest.mark.parametrize('failure', [None, 'signature', 'invalidated', 'missing', 'corrupt', 'replay_missing', 'drift'])
def test_linux_host_transaction(tmp_path, monkeypatch, failure):
    now = datetime.now(timezone.utc)
    key = b'x' * 32
    jd = 'sha256:' + 'a' * 64
    p = proof()
    consent = issue_linux_send_consent(targets=(target(),),
        bindings=((target().opportunity_id, jd, p.cover_sha256, p.family_id),),
        presented_at=(now-timedelta(minutes=2)).isoformat(),
        approved_at=(now-timedelta(minutes=1)).isoformat(),
        expires_at=(now+timedelta(minutes=10)).isoformat(), max_sends=1,
        signing_key=key, user_decision=lambda: True)
    if failure == 'signature':
        consent = replace(consent, signature='invalid')
    replay = tmp_path / 'private' / 'replay.json'
    initialize_replay_store(replay)
    store = tmp_path / 'invalidation.json'
    record_observation(store, create_if_missing=True, opportunity_id=target().opportunity_id,
        vacancy_id=target().vacancy_id, accepted_exact_jd_sha256=jd,
        observed_exact_jd_sha256=jd, state='LIVE_CHANGED' if failure == 'invalidated' else 'LIVE_UNCHANGED',
        observed_at=now.isoformat(), reason_code='synthetic')
    if failure == 'missing':
        store.unlink()
    if failure == 'corrupt':
        store.write_text('{')
    if failure == 'replay_missing':
        replay.unlink()
    backend = Backend()
    backend.proof_change = {'accepted_exact_jd_sha256': jd,
                            'checked_at': now.isoformat()}
    if failure == 'drift':
        backend.proof_change['accepted_exact_jd_sha256'] = 'sha256:' + 'b'*64
    monkeypatch.setattr(p7, 'validate_cover_format', lambda _: None)
    monkeypatch.setattr(p7, 'verify_editorial_review', lambda **_: None)
    monkeypatch.setattr(runtime, 'build_vps_prepare_runtime', lambda: object())
    monkeypatch.setattr(runtime, 'VpsApplicationLauncher', lambda: object())
    monkeypatch.setattr(oauth, 'vps_sheets_oauth_port', lambda: SimpleNamespace(session=object()))
    def native_context(*args, **kwargs):
        surface = kwargs['surface_factory'](port=19235)
        assert surface._runtime_launcher is not None
        assert surface._coordinator._allowed_actions == frozenset({
            'bind_popup_target', 'submit_popup_once'})
        surface._server.server_close()
        assert kwargs['extension_context'] is runtime._verified_context
        return nullcontext(object())
    monkeypatch.setattr(native, 'NativeP7HH', native_context)
    monkeypatch.setattr(connected, 'ConnectedP7Backend', lambda *a, **k: backend)
    args = dict(packet={'items': {target().opportunity_id: {}}}, state_root=tmp_path,
                consent=consent, signing_key=key, replay_store_path=replay,
                invalidation_store_path=store)
    if failure not in (None, 'drift'):
        with pytest.raises((p7.P7Stop, InvalidationStoreError, InvalidatedOpportunityError,
                            FileNotFoundError)):
            runtime.run_vps_authorized_submit(**args)
    else:
        result = runtime.run_vps_authorized_submit(**args)
        if failure is None:
            assert result['status'] == 'PASS'
            assert backend.calls.count('submit') == 1
            assert backend.calls.index('read_log') < backend.calls.index('mark_sent')
            assert backend.calls[-1] == 'read_pipeline'
        else:
            assert result['status'] != 'PASS'
    if failure:
        assert backend.calls.count('submit') == 0


def test_surface_launcher_shared_by_bind_and_single_submit(monkeypatch):
    from resume_adaptation import hh_application_surface as app
    calls = []
    surface = app.BrowserNativeApplicationSurface(port=19234,
        runtime_launcher=lambda: calls.append('vps_launch') or 'synthetic-extension')
    monkeypatch.setattr(app, 'launch_dedicated_chrome_application',
        lambda **_: pytest.fail('Windows launcher used'))
    coordinator = surface._coordinator
    monkeypatch.setattr(coordinator, 'reset_ready', lambda: None)
    monkeypatch.setattr(coordinator, 'wait_ready', lambda **_: None)
    monkeypatch.setattr(coordinator, 'begin_bind', lambda **_: 1)
    monkeypatch.setattr(coordinator, 'begin_submit', lambda **_: calls.append('submit') or 2)
    bound = object.__new__(app.TargetBindingResult)
    sent = object.__new__(app.SubmissionReconciliationResult)
    monkeypatch.setattr(coordinator, 'wait_result', lambda request, **_: bound if request == 1 else sent)
    with surface:
        args = dict(url='https://hh.ru/vacancy/123456789', vacancy_id='123456789',
                    target_fingerprint='sha256:'+'a'*64, submission_id='SUB-0022')
        assert surface.bind_target(**args) is bound
        assert surface.submit_once(**args, snapshot_reference='synthetic') is sent
    assert calls == ['vps_launch', 'submit']
