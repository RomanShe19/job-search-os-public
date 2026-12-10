from dataclasses import replace
from pathlib import Path

import pytest
from hh_retrieval.action3_jd_invalidation import record_observation
from test_semantic_authorized_submit import Backend, NOW, authority, proof, target

from resume_adaptation.semantic_authorized_submit import P7Block, P7Stop, submit_authorized


@pytest.mark.parametrize('state', ['missing', 'corrupt', 'LIVE_CHANGED'])
def test_store_blocks_ready_proof_and_dispatch(tmp_path: Path, state: str):
    path = tmp_path / 'store.json'
    if state == 'corrupt':
        path.write_text('{')
    elif state == 'LIVE_CHANGED':
        record_observation(path, create_if_missing=True, opportunity_id=target().opportunity_id,
            vacancy_id=target().vacancy_id, accepted_exact_jd_sha256='sha256:' + 'a'*64,
            observed_exact_jd_sha256='sha256:' + ('a' if state == 'LIVE_UNCHANGED' else 'b')*64, state=state,
            observed_at=NOW.isoformat(), reason_code=state)
    error = P7Block if state == 'LIVE_CHANGED' else P7Stop
    with pytest.raises(error, match='ACTION3_'):
        replace(proof(), accepted_exact_jd_sha256='sha256:' + 'a'*64).verify(target(), now=NOW, invalidation_store_path=path)
    b = Backend()
    b.proof_change = {"accepted_exact_jd_sha256": "sha256:" + "a"*64}
    result = submit_authorized((target().opportunity_id,), authority=authority(),
        trusted_user_decision=lambda _: True, backend=b, now=lambda: NOW,
        invalidation_store_path=path)
    assert result['submit_attempts'] == 0
    assert 'submit' not in b.calls


def test_requalified_proof_passes(tmp_path, monkeypatch):
    from hh_retrieval.action3_jd_invalidation import clear_invalidation_after_requalification
    from resume_adaptation import semantic_authorized_submit as p7

    path = tmp_path / 'store.json'
    record_observation(path, create_if_missing=True, opportunity_id=target().opportunity_id,
        vacancy_id=target().vacancy_id, accepted_exact_jd_sha256='sha256:' + 'a'*64,
        observed_exact_jd_sha256='sha256:' + 'b'*64, state='LIVE_CHANGED',
        observed_at=NOW.isoformat(), reason_code='LIVE_CHANGED')
    clear_invalidation_after_requalification(path, opportunity_id=target().opportunity_id,
        vacancy_id=target().vacancy_id, new_accepted_exact_jd_sha256='sha256:' + 'b'*64,
        requalification_receipt_id='R1', editorial_approval_ref='E1', cleared_at=NOW.isoformat())
    monkeypatch.setattr(p7, 'validate_cover_format', lambda _: None)
    monkeypatch.setattr(p7, 'verify_editorial_review', lambda **_: None)
    with pytest.raises(P7Block, match="ACTION3_JD_INVALIDATED"):
        replace(proof(), accepted_exact_jd_sha256='sha256:' + 'a'*64).verify(target(), now=NOW, invalidation_store_path=path)
    replace(proof(), accepted_exact_jd_sha256="sha256:" + "b"*64).verify(
        target(), now=NOW, invalidation_store_path=path)


def test_invalidation_during_bind_blocks_dispatch(tmp_path, monkeypatch):
    from resume_adaptation import semantic_authorized_submit as p7

    path = tmp_path / 'store.json'
    def observe(state):
        record_observation(path, create_if_missing=True, opportunity_id=target().opportunity_id,
            vacancy_id=target().vacancy_id, accepted_exact_jd_sha256='sha256:' + 'a'*64,
            observed_exact_jd_sha256='sha256:' + ('a' if state == 'LIVE_UNCHANGED' else 'b')*64, state=state,
            observed_at=NOW.isoformat(), reason_code=state)
    observe('LIVE_UNCHANGED')
    monkeypatch.setattr(p7, 'validate_cover_format', lambda _: None)
    monkeypatch.setattr(p7, 'verify_editorial_review', lambda **_: None)
    b = Backend()
    b.proof_change = {"accepted_exact_jd_sha256": "sha256:" + "a"*64}
    original = b.bind_exact
    def bind(*args):
        observe('LIVE_CHANGED')
        return original(*args)
    monkeypatch.setattr(b, 'bind_exact', bind)
    result = submit_authorized((target().opportunity_id,), authority=authority(),
        trusted_user_decision=lambda _: True, backend=b, now=lambda: NOW,
        invalidation_store_path=path)
    assert result['submit_attempts'] == 0
    assert result['items'][0]['reason'] == 'ACTION3_JD_INVALIDATED'
    assert 'submit' not in b.calls


@pytest.mark.parametrize('accepted', [None, '', ' ', 'sha256:bad', 123])
def test_configured_store_requires_accepted_hash(tmp_path, accepted):
    path = tmp_path / 'store.json'
    with pytest.raises(P7Block, match='ACTION3_ACCEPTED_JD_HASH_MISSING'):
        replace(proof(), accepted_exact_jd_sha256=accepted).verify(
            target(), now=NOW, invalidation_store_path=path)
    b = Backend()
    b.proof_change = {'accepted_exact_jd_sha256': accepted}
    result = submit_authorized((target().opportunity_id,), authority=authority(),
        trusted_user_decision=lambda _: True, backend=b, now=lambda: NOW,
        invalidation_store_path=path)
    assert result['submit_attempts'] == 0
    assert result['items'][0]['reason'] == 'ACTION3_ACCEPTED_JD_HASH_MISSING'
    assert 'submit' not in b.calls
