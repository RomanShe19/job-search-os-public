"""Private content-addressed semantic decisions; never evidence of live readiness."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from .verification_codex import VerificationSemanticError, validate_response
from .verification_models import FullJDSemanticDecision


class SemanticCacheError(RuntimeError):
    """Local semantic cache failed integrity validation."""


def semantic_cache_key(*, vacancy_id: str, normalized_jd_sha256: str,
                       policy_digest: str, profile_digest: str, contract_digest: str,
                       adapter_ref: str, sourcing_only: bool) -> str:
    payload = [vacancy_id, normalized_jd_sha256, policy_digest, profile_digest,
               contract_digest, adapter_ref, sourcing_only]
    return hashlib.sha256(json.dumps(payload, separators=(',', ':')).encode()).hexdigest()


class SemanticCache:
    """Load and validate all entries before use; persistence is caller-serial."""

    def __init__(self, vroot: Path):
        self.path = vroot / 'semantic_cache.json'
        self.entries: dict[str, dict] = {}
        self._operate(None)

    def _validate(self, entry: dict) -> tuple[FullJDSemanticDecision, dict]:
        from .verification_service import _validate_semantic_metadata

        if set(entry) != {'context', 'decision', 'metadata', 'integrity_sha256'}:
            raise SemanticCacheError('CACHE_SCHEMA')
        content = {key: entry[key] for key in ('context', 'decision', 'metadata')}
        if entry['integrity_sha256'] != self._digest(content):
            raise SemanticCacheError('CACHE_INTEGRITY')
        context = entry['context']
        if type(context['sourcing_only']) is not bool:
            raise SemanticCacheError('CACHE_SCHEMA')
        decision = validate_response(entry['decision'], expected_id=context['vacancy_id'],
                                     sourcing_only=context['sourcing_only'])
        metadata = entry['metadata']
        _validate_semantic_metadata(metadata, sourcing_only=context['sourcing_only'])
        if (metadata['adapter_ref'] != context['adapter_ref']
                or metadata['contract_digest'] != context['contract_digest']):
            raise SemanticCacheError('CACHE_METADATA_MISMATCH')
        return decision, dict(metadata)

    def _operate(self, addition: tuple[str, dict] | None) -> None:
        try:
            if any(p.is_symlink() for p in (self.path, *self.path.parents)):
                raise SemanticCacheError('CACHE_SYMLINK')
            lock = self.path.with_suffix('.lock')
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), 0o600)
            with os.fdopen(fd, 'r+b') as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise SemanticCacheError('CACHE_LOCK_INVALID')
                if os.name == 'posix':
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX)
                else:
                    import msvcrt
                    handle.write(b'0')
                    handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                entries = {}
                if self.path.exists():
                    read_fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
                    with os.fdopen(read_fd) as source:
                        mode = os.fstat(source.fileno()).st_mode
                        if not stat.S_ISREG(mode) or (os.name == 'posix' and mode & 0o077):
                            raise SemanticCacheError('CACHE_PERMISSIONS')
                        payload = json.load(source)
                    if set(payload) != {'schema_version', 'entries'} or payload['schema_version'] != 1:
                        raise SemanticCacheError('CACHE_SCHEMA')
                    entries = payload['entries']
                    if not isinstance(entries, dict):
                        raise SemanticCacheError('CACHE_SCHEMA')
                    for key, entry in entries.items():
                        if key != semantic_cache_key(**entry['context']):
                            raise SemanticCacheError('CACHE_KEY_MISMATCH')
                        self._validate(entry)
                if addition is not None:
                    key, entry = addition
                    self._validate(entry)
                    entries[key] = entry
                    tmp_fd, name = tempfile.mkstemp(dir=self.path.parent, prefix='.semantic-cache-')
                    try:
                        with os.fdopen(tmp_fd, 'w') as target:
                            os.fchmod(target.fileno(), 0o600)
                            json.dump({'schema_version': 1, 'entries': entries}, target)
                            target.flush()
                            os.fsync(target.fileno())
                        os.replace(name, self.path)
                    finally:
                        if os.path.exists(name):
                            os.unlink(name)
                self.entries = entries
        except SemanticCacheError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError, VerificationSemanticError,
                RuntimeError) as exc:
            raise SemanticCacheError('CACHE_INVALID') from exc

    def get(self, context: dict) -> tuple[FullJDSemanticDecision, dict] | None:
        entry = self.entries.get(semantic_cache_key(**context))
        return None if entry is None else self._validate(entry)

    @staticmethod
    def _digest(content: dict) -> str:
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()

    def put(self, context: dict, decision: FullJDSemanticDecision, metadata: dict) -> None:
        entry = {'context': context, 'decision': decision.as_dict(), 'metadata': metadata}
        entry['integrity_sha256'] = self._digest(entry)
        self._operate((semantic_cache_key(**context), entry))
