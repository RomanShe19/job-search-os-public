from dataclasses import replace
from datetime import timedelta

import pytest
from hh_retrieval.action3_jd_invalidation import record_observation
from test_semantic_authorized_submit import Backend, NOW, proof, target

from resume_adaptation.semantic_authorized_submit import AuthorizedSubmitCoordinator, P7Stop
from resume_adaptation.semantic_p7_linux_consent import (
    consume_linux_send_consent, initialize_replay_store, issue_linux_send_consent,
    linux_send_authority, verify_linux_send_consent,
)

KEY = b'x' * 32
JD = 'sha256:' + 'a' * 64


def consent():
    p = proof()
    return issue_linux_send_consent(targets=(target(),),
        bindings=((target().opportunity_id, JD, p.cover_sha256, p.family_id),),
        presented_at=(NOW - timedelta(minutes=2)).isoformat(),
        approved_at=(NOW - timedelta(minutes=1)).isoformat(),
        expires_at=(NOW + timedelta(minutes=15)).isoformat(), max_sends=1,
        signing_key=KEY, user_decision=lambda: True, now=NOW)


def test_round_trip_coordinator(tmp_path, monkeypatch):
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    from resume_adaptation import semantic_authorized_submit as p7
    monkeypatch.setattr(p7, 'validate_cover_format', lambda _: None)
    monkeypatch.setattr(p7, 'verify_editorial_review', lambda **_: None)
    c = consent()
    replay = tmp_path / 'private' / 'replay.json'
    initialize_replay_store(replay)
    store = tmp_path / 'invalidation.json'
    record_observation(store, create_if_missing=True, opportunity_id=target().opportunity_id,
        vacancy_id=target().vacancy_id, accepted_exact_jd_sha256=JD,
        observed_exact_jd_sha256=JD, state='LIVE_UNCHANGED', observed_at=NOW.isoformat(), reason_code='test')
    b = Backend()
    b.proof_change = {'accepted_exact_jd_sha256': JD}
    with linux_send_authority(c, signing_key=KEY, replay_store_path=replay,
                              invalidation_store_path=store, now=NOW) as (a, decision):
        result = AuthorizedSubmitCoordinator(invalidation_store_path=store).submit_authorized(
            (target().opportunity_id,), authority=a, trusted_user_decision=decision,
            backend=b, now=lambda: NOW, sleep=lambda _: None)
    assert result['status'] == 'PASS'
    with pytest.raises(P7Stop, match='REPLAY'):
        consume_linux_send_consent(c, signing_key=KEY, replay_store_path=replay, now=NOW)


@pytest.mark.parametrize('change', ['cover', 'jd', 'targets', 'source', 'time', 'expired'])
def test_tampering_fails_without_submit(change):
    c = consent()
    a = c.authority
    if change in ('cover', 'jd'):
        binding = list(c.bindings[0])
        binding[2 if change == 'cover' else 1] = 'sha256:' + 'b' * 64
        c = replace(c, bindings=(tuple(binding),))
    elif change == 'targets':
        c = replace(c, authority=replace(a, targets=(replace(target(), company='other'),)))
    elif change == 'source':
        c = replace(c, authority=replace(a, source='AUTOMATION'))
    elif change == 'time':
        c = replace(c, authority=replace(a, presented_at=a.approved_at))
    else:
        c = replace(c, authority=replace(a, expires_at=(NOW-timedelta(seconds=1)).isoformat()))
    b = Backend()
    with pytest.raises(P7Stop):
        verify_linux_send_consent(c, signing_key=KEY, now=NOW)
    assert 'submit' not in b.calls


def test_corrupt_store_fails(tmp_path):
    path = tmp_path / 'private' / 'replay.json'
    initialize_replay_store(path)
    path.write_text('{')
    with pytest.raises(P7Stop, match='STORE_INVALID'):
        consume_linux_send_consent(consent(), signing_key=KEY, replay_store_path=path, now=NOW)


def test_order_tampering():
    first = target()
    second = replace(first, opportunity_id='OPP-9999', vacancy_id='99999999')
    c = consent()
    bindings = (c.bindings[0], ('OPP-9999', JD, proof().cover_sha256, proof().family_id))
    c = issue_linux_send_consent(targets=(first, second), bindings=bindings,
        presented_at=c.authority.presented_at, approved_at=c.authority.approved_at,
        expires_at=c.authority.expires_at, max_sends=2, signing_key=KEY,
        user_decision=lambda: True, now=NOW)
    with pytest.raises(P7Stop):
        verify_linux_send_consent(replace(c, authority=replace(c.authority,
            targets=(second, first))), signing_key=KEY, now=NOW)


def test_oauth_private_token_required(tmp_path, monkeypatch):
    from resume_adaptation.vps_sheets_oauth_port import vps_sheets_oauth_port
    from resume_adaptation.issue147_google_sheets_port import GoogleSheetsPortError
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    token = tmp_path / 'token.json'
    token.write_text('{}')
    token.chmod(0o644)
    with pytest.raises(GoogleSheetsPortError, match='NOT_PRIVATE'):
        vps_sheets_oauth_port(token)
    token.unlink()
    with pytest.raises(GoogleSheetsPortError, match='UNAVAILABLE'):
        vps_sheets_oauth_port(token)


@pytest.mark.parametrize('field,value', [('cover_sha256', 'sha256:' + 'b'*64),
                                        ('accepted_exact_jd_sha256', 'sha256:' + 'b'*64),
                                        ('family_id', 'wrong')])
def test_proof_drift_blocks_submit(tmp_path, monkeypatch, field, value):
    from resume_adaptation import semantic_authorized_submit as p7
    monkeypatch.setattr(p7, 'validate_cover_format', lambda _: None)
    monkeypatch.setattr(p7, 'verify_editorial_review', lambda **_: None)
    c = consent()
    replay = tmp_path / 'private' / 'replay.json'
    initialize_replay_store(replay)
    store = tmp_path / 'invalidation.json'
    record_observation(store, create_if_missing=True, opportunity_id=target().opportunity_id,
        vacancy_id=target().vacancy_id, accepted_exact_jd_sha256=JD,
        observed_exact_jd_sha256=JD, state='LIVE_UNCHANGED', observed_at=NOW.isoformat(), reason_code='test')
    b = Backend()
    b.proof_change = {'accepted_exact_jd_sha256': JD, field: value}
    with linux_send_authority(c, signing_key=KEY, replay_store_path=replay,
                              invalidation_store_path=store, now=NOW) as (a, decision):
        result = AuthorizedSubmitCoordinator(invalidation_store_path=store).submit_authorized(
            (target().opportunity_id,), authority=a, trusted_user_decision=decision,
            backend=b, now=lambda: NOW)
    assert result['submit_attempts'] == 0
    assert 'submit' not in b.calls


@pytest.mark.parametrize('expires,source,decision', [
    ((NOW + timedelta(hours=25)).isoformat(), 'LINUX_INTERACTIVE_USER_DECISION', True),
    ((NOW + timedelta(hours=1)).isoformat(), 'AUTOMATION', True),
    ((NOW + timedelta(hours=1)).isoformat(), 'LINUX_INTERACTIVE_USER_DECISION', False),
])
def test_issuance_denies_untrusted_or_unbounded_scope(expires, source, decision):
    with pytest.raises(P7Stop):
        issue_linux_send_consent(targets=(target(),), bindings=consent().bindings,
            presented_at=(NOW-timedelta(minutes=2)).isoformat(),
            approved_at=(NOW-timedelta(minutes=1)).isoformat(), expires_at=expires,
            max_sends=1, signing_key=KEY, user_decision=lambda: decision,
            source=source, now=NOW)
