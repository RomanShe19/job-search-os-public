"""Private durable Action 3 safety state. No external writes or authority."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from enum import Enum
from datetime import datetime
from pathlib import Path

from .runtime_paths import default_state_root


class Action3OutcomeKind(str, Enum):
    LIVE_UNCHANGED = 'LIVE_UNCHANGED'
    LIVE_CHANGED = 'LIVE_CHANGED'
    CLOSED_ARCHIVED = 'CLOSED_ARCHIVED'
    UNKNOWN = 'UNKNOWN'


class InvalidationStoreError(RuntimeError):
    """Safety state cannot be trusted."""


class InvalidatedOpportunityError(RuntimeError):
    """Requalification and renewed editorial approval required."""


def compute_normalized_jd_sha256(*, vacancy_id: str, title: str,
                                 company_name: str, description: str) -> str:
    payload = [' '.join(v.split()) for v in (vacancy_id, title, company_name, description)]
    return 'sha256:' + hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                               separators=(',', ':')).encode()).hexdigest()


def default_invalidation_store_path() -> Path:
    return default_state_root() / 'action3' / 'invalidation_store.json'


def _hash(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None


def _iso_timestamp(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except ValueError:
        return False


def _safe(path: Path) -> None:
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise InvalidationStoreError('SYMLINK_STORE')


@contextmanager
def _locked(path: Path):
    try:
        _safe(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = path.with_suffix('.lock')
        _safe(lock)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'r+b') as handle:
            if os.name == 'posix':
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            else:
                import msvcrt
                handle.write(b'0')
                handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            yield
    except (OSError, ValueError) as exc:
        raise InvalidationStoreError('STORE_UNAVAILABLE') from exc


def _load(path: Path, *, initialize: bool = False) -> dict:
    _safe(path)
    if initialize and not path.exists():
        return {'schema_version': 1, 'records': []}
    try:
        if path.stat().st_mode & 0o444 == 0:
            raise InvalidationStoreError('STORE_UNREADABLE')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data.get('schema_version') != 1 or not isinstance(data.get('records'), list):
            raise ValueError('schema')
        for r in data['records']:
            if not isinstance(r, dict) or 'observed_exact_jd_sha256' not in r or any(not isinstance(r.get(k), str) or not r[k].strip() for k in
                    ('opportunity_id', 'vacancy_id', 'observed_at', 'reason_code')):
                raise ValueError('record')
            if r.get('state') not in {v.value for v in Action3OutcomeKind} | {'CLEARED'}:
                raise ValueError('state')
            if not _hash(r.get('accepted_exact_jd_sha256')):
                raise ValueError('baseline')
            if r.get('observed_exact_jd_sha256') is not None and not _hash(r['observed_exact_jd_sha256']):
                raise ValueError('observed')
            if r['state'] == 'CLEARED' and (
                    any(not isinstance(r.get(k), str) or not r[k].strip()
                        for k in ('requalification_receipt_id', 'editorial_approval_ref'))
                    or not _iso_timestamp(r.get('cleared_at'))):
                raise ValueError('clearance')
        return data
    except (OSError, ValueError, TypeError) as exc:
        raise InvalidationStoreError('STORE_INVALID') from exc


def _save(path: Path, data: dict) -> None:
    _safe(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.action3-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        if os.name == 'posix':
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def record_observation(store_path: Path, *, create_if_missing: bool = False, **record: str | None) -> None:
    if (not _hash(record.get('accepted_exact_jd_sha256'))
            or record.get('state') not in {v.value for v in Action3OutcomeKind}
            or (record.get('observed_exact_jd_sha256') is not None
                and not _hash(record['observed_exact_jd_sha256']))
            or any(not isinstance(record.get(k), str) or not record[k].strip()
                   for k in ('opportunity_id', 'vacancy_id', 'observed_at', 'reason_code'))):
        raise InvalidationStoreError('INVALID_OBSERVATION')
    path = Path(store_path)
    with _locked(path):
        data = _load(path, initialize=create_if_missing)
        # Append observations: later unchanged observations never erase active holds.
        data['records'].append(record)
        _save(path, data)
        _load(path)


def assert_not_invalidated(store_path: Path, *, opportunity_id: str, vacancy_id: str,
                           accepted_exact_jd_sha256: str | None = None) -> None:
    path = Path(store_path)
    with _locked(path):
        for r in _load(path)['records']:
            if r['opportunity_id'] != opportunity_id and r['vacancy_id'] != vacancy_id:
                continue
            if r['state'] not in ('LIVE_UNCHANGED', 'CLEARED'):
                raise InvalidatedOpportunityError('ACTIVE_INVALIDATION')
            if accepted_exact_jd_sha256 is not None and (
                    accepted_exact_jd_sha256 != r['accepted_exact_jd_sha256']
                    or (r['state'] != 'CLEARED' and r['observed_exact_jd_sha256'] is not None
                        and accepted_exact_jd_sha256 != r['observed_exact_jd_sha256'])):
                raise InvalidatedOpportunityError('BASELINE_MISMATCH')


def clear_invalidation_after_requalification(store_path: Path, *, opportunity_id: str,
        vacancy_id: str, new_accepted_exact_jd_sha256: str, requalification_receipt_id: str,
        editorial_approval_ref: str, cleared_at: str) -> None:
    if not (_hash(new_accepted_exact_jd_sha256) and requalification_receipt_id.strip()
            and editorial_approval_ref.strip() and _iso_timestamp(cleared_at)):
        raise InvalidatedOpportunityError('REQUALIFICATION_REQUIRED')
    path = Path(store_path)
    with _locked(path):
        data = _load(path)
        matches = [r for r in data['records'] if r['opportunity_id'] == opportunity_id or r['vacancy_id'] == vacancy_id]
        if not matches or any(r['opportunity_id'] != opportunity_id or r['vacancy_id'] != vacancy_id for r in matches):
            raise InvalidatedOpportunityError('IDENTITY_MISMATCH')
        active = [r for r in matches if r['state'] not in ('LIVE_UNCHANGED', 'CLEARED')]
        if any(r['state'] == 'CLOSED_ARCHIVED' for r in active):
            raise InvalidatedOpportunityError('CLOSED_VACANCY')
        changed = [r for r in active if r['state'] == 'LIVE_CHANGED']
        if changed and changed[-1]['observed_exact_jd_sha256'] != new_accepted_exact_jd_sha256:
            raise InvalidatedOpportunityError('CHANGED_JD_MISMATCH')
        if not active and matches[-1]['observed_exact_jd_sha256'] != new_accepted_exact_jd_sha256:
            raise InvalidatedOpportunityError('CHANGED_JD_MISMATCH')
        for r in matches:
            r.update(state='CLEARED', accepted_exact_jd_sha256=new_accepted_exact_jd_sha256,
                     requalification_receipt_id=requalification_receipt_id,
                     editorial_approval_ref=editorial_approval_ref, cleared_at=cleared_at)
        _save(path, data)
