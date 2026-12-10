import json
import threading

import pytest

from hh_retrieval.action3_jd_invalidation import compute_normalized_jd_sha256
from hh_retrieval.verification_semantic_cache import SemanticCache, SemanticCacheError, semantic_cache_key
from hh_retrieval.verification_service import verify, VerificationServiceError
from hh_retrieval.verification_state import read_verification_manifest
from hh_retrieval.verification_models import VerificationReasonCode
from tests.test_verification_parallel_sourcing import (
    _setup_workspace, _live_outcome, _sourcing_decision, _sourcing_metadata,
)
from tests.qualification_helpers import NOW


def context(**changes):
    value = dict(vacancy_id='101', normalized_jd_sha256='jd', policy_digest='policy',
                 profile_digest='profile', contract_digest=_sourcing_metadata()['contract_digest'],
                 adapter_ref=_sourcing_metadata()['adapter_ref'], sourcing_only=True)
    return value | changes


@pytest.mark.parametrize('field', ['vacancy_id', 'normalized_jd_sha256', 'policy_digest',
                                   'profile_digest', 'contract_digest', 'adapter_ref', 'sourcing_only'])
def test_key_binds_all_inputs(field):
    assert semantic_cache_key(**context()) != semantic_cache_key(**context(**{field: False if field == 'sourcing_only' else 'changed'}))


def test_normalization_ignores_whitespace():
    a = dict(vacancy_id='101', title='PM', company_name='Acme', description='deliver projects')
    assert compute_normalized_jd_sha256(**a) == compute_normalized_jd_sha256(**(a | {'description': ' deliver  projects\n'}))
    for field in ('title', 'company_name', 'description'):
        assert compute_normalized_jd_sha256(**a) != compute_normalized_jd_sha256(**(a | {field: 'changed'}))


@pytest.mark.parametrize('damage', ['json', 'symlink', 'decision', 'metadata'])
def test_store_rejects_corruption(tmp_path, damage):
    store = SemanticCache(tmp_path)
    store.put(context(), _sourcing_decision('101'), _sourcing_metadata())
    path = store.path
    if damage == 'json':
        path.write_text('{')
    elif damage == 'symlink':
        target = tmp_path / 'target'
        path.rename(target)
        path.symlink_to(target)
    else:
        payload = json.loads(path.read_text())
        entry = next(iter(payload['entries'].values()))
        if damage == 'decision':
            entry['decision']['vacancy_id'] = '999'
        else:
            entry['metadata']['tools_used'] = 1
        path.write_text(json.dumps(payload))
    with pytest.raises(SemanticCacheError):
        SemanticCache(tmp_path)


def test_cache_service_parallel_serial_persistence_and_hits(tmp_path, monkeypatch):
    ids = ['101', '102', '103', '104']
    oroot, qroot, vroot, config, qid = _setup_workspace(tmp_path, ids)
    writes = []
    original = SemanticCache.put

    def put(self, *args):
        writes.append(threading.current_thread())
        return original(self, *args)

    monkeypatch.setattr(SemanticCache, 'put', put)

    class Fetcher:
        def fetch(self, request):
            return _live_outcome(request.vacancy_id)

    calls = []

    def semantic(evidence, policy, profile):
        calls.append(evidence.vacancy_id)
        return _sourcing_decision(evidence.vacancy_id), _sourcing_metadata()

    kwargs = dict(operator_root=oroot, qualification_root=qroot, verification_root=vroot,
                  qualification_config=config, qualification_id=qid, now=NOW, fetcher=Fetcher(),
                  semantic_verifier=semantic, sourcing_only=True, use_semantic_cache=True,
                  semantic_workers=4, sleeper=lambda _: None)
    first = verify(**kwargs)
    assert len(calls) == 4
    assert writes == [threading.main_thread()] * 4
    # New run rather than immutable artifact replay.
    from datetime import timedelta
    second = verify(**(kwargs | {'now': NOW + timedelta(seconds=1)}))
    assert len(calls) == 4
    manifest = read_verification_manifest(vroot, second.verification_id)
    assert manifest['runtime_summary']['semantic_calls'] == 0
    assert manifest['runtime_summary']['semantic_cache_hits'] == 4
    assert first.verification_id != second.verification_id
    (vroot / 'semantic_cache.json').write_text('{')
    with pytest.raises(VerificationServiceError) as caught:
        verify(**(kwargs | {'now': NOW + timedelta(seconds=2)}))
    assert caught.value.reason_code is VerificationReasonCode.LOCAL_STATE_INVALID


def test_full_cache_hit_still_final_verifies(tmp_path):
    from datetime import timedelta
    from tests.test_verification_service import _SemanticVerifier, _FinalVerifier, _decision
    oroot, qroot, vroot, config, qid = _setup_workspace(tmp_path, ['101'])
    semantic = _SemanticVerifier({'101': _decision('101')})
    final = _FinalVerifier()

    class Fetcher:
        def fetch(self, request):
            return _live_outcome(request.vacancy_id)

    kwargs = dict(operator_root=oroot, qualification_root=qroot, verification_root=vroot,
                  qualification_config=config, qualification_id=qid, now=NOW, fetcher=Fetcher(),
                  semantic_verifier=semantic, final_verifier=final, use_semantic_cache=True,
                  sleeper=lambda _: None)
    verify(**kwargs)
    result = verify(**(kwargs | {'now': NOW + timedelta(seconds=1)}))
    assert semantic.calls == ['101']
    assert final.calls == ['101', '101']
    assert result.ready_ids == ('101',)


@pytest.mark.parametrize('field', ['normalized_jd_sha256', 'policy_digest', 'profile_digest', 'sourcing_only'])
def test_store_misses_when_context_changes(tmp_path, field):
    store = SemanticCache(tmp_path)
    store.put(context(), _sourcing_decision('101'), _sourcing_metadata())
    assert store.get(context()) is not None
    assert store.get(context(**{field: False if field == 'sourcing_only' else 'changed'})) is None


def test_normalized_jd_retrieval_timestamp_does_not_change_key(tmp_path):
    from dataclasses import replace
    from datetime import timedelta
    evidence = _live_outcome('101').evidence
    refreshed = replace(evidence, retrieved_at=NOW + timedelta(hours=1),
                        description='  ' + evidence.description.replace(' ', '\n  '))

    def jd(item):
        return compute_normalized_jd_sha256(vacancy_id=item.vacancy_id, title=item.title,
                                           company_name=item.company_name,
                                           description=item.description)

    store = SemanticCache(tmp_path)
    store.put(context(normalized_jd_sha256=jd(evidence)), _sourcing_decision('101'), _sourcing_metadata())
    assert store.get(context(normalized_jd_sha256=jd(refreshed))) is not None
