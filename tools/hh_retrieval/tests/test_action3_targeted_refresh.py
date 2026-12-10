from concurrent.futures import ProcessPoolExecutor

import pytest

from hh_retrieval.action3_jd_invalidation import (
    InvalidationStoreError,
    InvalidatedOpportunityError,
    assert_not_invalidated,
    clear_invalidation_after_requalification,
    compute_normalized_jd_sha256,
    record_observation,
)

A = 'sha256:' + 'a' * 64
B = 'sha256:' + 'b' * 64


def write(path, n=0, state='LIVE_CHANGED'):
    record_observation(path, create_if_missing=True, opportunity_id=f'OPP-{n:04d}', vacancy_id=str(n),
        accepted_exact_jd_sha256=A, observed_exact_jd_sha256=B,
        state=state, observed_at='2026-12-03T00:00:00Z', reason_code=state)


def test_normalization():
    values = dict(vacancy_id='123456', title=' A\r\n B ', company_name=' C ', description=' D  E ')
    assert compute_normalized_jd_sha256(**values) == compute_normalized_jd_sha256(
        vacancy_id='123456', title='A B', company_name='C', description='D E')


def test_process_writes_and_reload(tmp_path):
    path = tmp_path / 'store.json'
    with ProcessPoolExecutor(4) as pool:
        list(pool.map(write, [path]*8, range(8)))
    for n in range(8):
        with pytest.raises(InvalidatedOpportunityError):
            assert_not_invalidated(path, opportunity_id=f'OPP-{n:04d}', vacancy_id=str(n))
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('mode', ['missing', 'corrupt', 'symlink', 'unreadable'])
def test_unavailable(tmp_path, mode):
    path = tmp_path / 'store.json'
    if mode == 'corrupt':
        path.write_text('{}')
    if mode == 'symlink':
        path.symlink_to(tmp_path / 'absent')
    if mode == 'unreadable':
        path.write_text('{}')
        path.chmod(0)
    with pytest.raises(InvalidationStoreError):
        assert_not_invalidated(path, opportunity_id='OPP-0000', vacancy_id='0')


def test_clear_requires_new_hash_and_editorial(tmp_path):
    path = tmp_path / 'store.json'
    write(path)
    args = dict(opportunity_id='OPP-0000', vacancy_id='0', requalification_receipt_id='R1',
                editorial_approval_ref='E1', cleared_at='2026-12-03T00:00:00Z')
    with pytest.raises(InvalidatedOpportunityError):
        clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256=A, **args)
    with pytest.raises(InvalidatedOpportunityError):
        clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256=B,
            **{**args, 'editorial_approval_ref': ''})
    clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256=B, **args)
    assert_not_invalidated(path, opportunity_id='OPP-0000', vacancy_id='0', accepted_exact_jd_sha256=B)


@pytest.mark.parametrize('outcome', ['LIVE_UNCHANGED', 'LIVE_CHANGED', 'CLOSED_ARCHIVED', 'UNKNOWN'])
def test_runner_four_outcomes(tmp_path, outcome):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from hh_retrieval.action3_targeted_refresh import Action3Target, run_targeted_action3_refresh
    from hh_retrieval.phase10 import ExactVacancyStatus

    url = 'https://hh.ru/vacancy/123456'
    digest = compute_normalized_jd_sha256(vacancy_id='123456', title='Title', company_name='Company', description='JD')
    evidence = SimpleNamespace(vacancy_id='123456', exact_url=url, title='Title',
        company_name='Company', description='JD', retrieved_at=datetime.now(UTC),
        vacancy_status=ExactVacancyStatus.ARCHIVED if outcome == 'CLOSED_ARCHIVED' else ExactVacancyStatus.LIVE,
        is_live=outcome != 'CLOSED_ARCHIVED')
    class Fetcher:
        def fetch(self, request):
            if outcome == 'UNKNOWN':
                raise TimeoutError('secret')
            return SimpleNamespace(evidence=evidence, failure=None)
    class Ground:
        def store_evidence(self, item):
            assert item is evidence
    path = tmp_path / 'store.json'
    receipt = run_targeted_action3_refresh([Action3Target('OPP-0001', '123456', url,
        A if outcome == 'LIVE_CHANGED' else digest)], store_path=path, create_if_missing=True,
        ground_truth_store=Ground(), receipt_path=tmp_path / 'receipt.json', fetcher=Fetcher())
    assert receipt['items'][0]['state'] == outcome
    assert receipt['hh_submits'] == receipt['sheets_writes'] == 0
    assert 'secret' not in (tmp_path / 'receipt.json').read_text()
    if outcome == 'LIVE_UNCHANGED':
        assert_not_invalidated(path, opportunity_id='OPP-0001', vacancy_id='123456')
    else:
        with pytest.raises(InvalidatedOpportunityError):
            assert_not_invalidated(path, opportunity_id='OPP-0001', vacancy_id='123456')


def test_unchanged_does_not_clear_hold_and_vacancy_alias_blocks(tmp_path):
    path = tmp_path / 'store.json'
    write(path)
    write(path, state='LIVE_UNCHANGED')
    with pytest.raises(InvalidatedOpportunityError):
        assert_not_invalidated(path, opportunity_id='OPP-OTHER', vacancy_id='0')


def test_unknown_clear_requires_explicit_hash(tmp_path):
    path = tmp_path / 'store.json'
    write(path, state='UNKNOWN')
    args = dict(opportunity_id='OPP-0000', vacancy_id='0', requalification_receipt_id='R1',
                editorial_approval_ref='E1', cleared_at='2026-12-03T00:00:00Z')
    with pytest.raises(InvalidatedOpportunityError):
        clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256='', **args)
    clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256=B, **args)
    assert_not_invalidated(path, opportunity_id='OPP-0000', vacancy_id='0')


@pytest.mark.parametrize('first,accepted', [('CLOSED_ARCHIVED', B), ('LIVE_CHANGED', A)])
def test_unknown_cannot_bypass_prior_active_record(tmp_path, first, accepted):
    path = tmp_path / 'store.json'
    write(path, state=first)
    write(path, state='UNKNOWN')
    before = path.read_bytes()
    with pytest.raises(InvalidatedOpportunityError):
        clear_invalidation_after_requalification(path, opportunity_id='OPP-0000', vacancy_id='0',
            new_accepted_exact_jd_sha256=accepted, requalification_receipt_id='R1',
            editorial_approval_ref='E1', cleared_at='2026-12-03T00:00:00Z')
    assert path.read_bytes() == before


def test_latest_changed_hash_required_even_after_unknown(tmp_path):
    path = tmp_path / 'store.json'
    write(path)
    write(path, state='UNKNOWN')
    clear_invalidation_after_requalification(path, opportunity_id='OPP-0000', vacancy_id='0',
        new_accepted_exact_jd_sha256=B, requalification_receipt_id='R1',
        editorial_approval_ref='E1', cleared_at='2026-12-03T00:00:00Z')
    assert_not_invalidated(path, opportunity_id='OPP-0000', vacancy_id='0', accepted_exact_jd_sha256=B)


def test_missing_or_deleted_store_requires_explicit_creation(tmp_path):
    path = tmp_path / 'store.json'
    record = dict(opportunity_id='OPP-0000', vacancy_id='0', accepted_exact_jd_sha256=A,
        observed_exact_jd_sha256=B, state='LIVE_CHANGED',
        observed_at='2026-12-03T00:00:00Z', reason_code='LIVE_CHANGED')
    for _ in range(2):
        with pytest.raises(InvalidationStoreError):
            record_observation(path, **record)
        assert not path.exists()
        record_observation(path, create_if_missing=True, **record)
        path.unlink()


@pytest.mark.parametrize('field,value', [
    ('requalification_receipt_id', None), ('requalification_receipt_id', ' '),
    ('editorial_approval_ref', None), ('editorial_approval_ref', ''),
    ('cleared_at', None), ('cleared_at', 'invalid'), ('cleared_at', '2026-12-03'),
    ('accepted_exact_jd_sha256', None), ('accepted_exact_jd_sha256', 'sha256:bad'),
])
def test_forged_cleared_record_rejected(tmp_path, field, value):
    import json

    path = tmp_path / 'store.json'
    write(path)
    data = json.loads(path.read_text())
    data['records'][0].update(state='CLEARED', requalification_receipt_id='R1',
        editorial_approval_ref='E1', cleared_at='2026-12-03T00:00:00Z')
    if value is None:
        data['records'][0].pop(field)
    else:
        data['records'][0][field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(InvalidationStoreError):
        assert_not_invalidated(path, opportunity_id='OPP-0000', vacancy_id='0')


def test_latest_of_multiple_changed_records_controls_clearance(tmp_path):
    path = tmp_path / 'store.json'
    write(path)
    newest = 'sha256:' + 'c'*64
    record_observation(path, opportunity_id='OPP-0000', vacancy_id='0',
        accepted_exact_jd_sha256=A, observed_exact_jd_sha256=newest,
        state='LIVE_CHANGED', observed_at='2026-12-03T00:00:00Z', reason_code='LIVE_CHANGED')
    write(path, state='UNKNOWN')
    args = dict(opportunity_id='OPP-0000', vacancy_id='0', requalification_receipt_id='R1',
        editorial_approval_ref='E1', cleared_at='2026-12-03T00:00:00Z')
    with pytest.raises(InvalidatedOpportunityError):
        clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256=B, **args)
    clear_invalidation_after_requalification(path, new_accepted_exact_jd_sha256=newest, **args)
    assert_not_invalidated(path, opportunity_id='OPP-0000', vacancy_id='0', accepted_exact_jd_sha256=newest)


def test_runner_does_not_recreate_missing_store_by_default(tmp_path):
    from hh_retrieval.action3_targeted_refresh import Action3Target, run_targeted_action3_refresh

    class Fetcher:
        def fetch(self, request):
            raise TimeoutError('synthetic')
    path = tmp_path / 'missing.json'
    with pytest.raises(InvalidationStoreError):
        run_targeted_action3_refresh([Action3Target('OPP-0001', '123456',
            'https://hh.ru/vacancy/123456', A)], store_path=path,
            ground_truth_store=None, fetcher=Fetcher(), receipt_path=tmp_path / 'receipt.json')
    assert not path.exists()
    assert not (tmp_path / 'receipt.json').exists()
