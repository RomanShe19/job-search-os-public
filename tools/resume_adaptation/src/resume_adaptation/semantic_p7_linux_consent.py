"""Trusted-host Linux consent seam; never a CLI approval switch.

The host owns the HMAC key and calls issue only after an independently verified
user decision. A signed packet alone does not establish that decision.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from .semantic_authorized_submit import ApprovedTarget, P7Stop, SendAuthority


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class LinuxSendConsent:
    authority: SendAuthority
    # Ordered OPP, accepted JD digest, cover digest, family ID.
    bindings: tuple[tuple[str, str, str, str], ...]
    nonce: str
    binding_sha256: str
    signature: str


def _payload(authority: SendAuthority, bindings: tuple, nonce: str) -> dict:
    return {"authority": asdict(authority), "bindings": bindings, "nonce": nonce}


def _validate(authority: SendAuthority, bindings: tuple, now: datetime) -> None:
    authority.verify(tuple(t.opportunity_id for t in authority.targets),
                     trusted_user_decision=lambda _: True, now=now)
    if authority.source != "LINUX_INTERACTIVE_USER_DECISION":
        raise P7Stop("LINUX_CONSENT_SOURCE_INVALID")
    if authority.consent_bindings != bindings:
        raise P7Stop("LINUX_CONSENT_BINDINGS_INVALID")
    if tuple(b[0] for b in bindings) != tuple(t.opportunity_id for t in authority.targets):
        raise P7Stop("LINUX_CONSENT_BINDINGS_INVALID")
    import re
    for opp, jd, cover, family in bindings:
        if not all(re.fullmatch(r"sha256:[a-f0-9]{64}", v) for v in (jd, cover)) or not family:
            raise P7Stop("LINUX_CONSENT_BINDINGS_INVALID")
    for value in (authority.presented_at, authority.approved_at, authority.expires_at):
        if datetime.fromisoformat(value.replace("Z", "+00:00")).utcoffset().total_seconds() != 0:
            raise P7Stop("LINUX_CONSENT_REQUIRES_UTC")


def issue_linux_send_consent(*, targets: tuple[ApprovedTarget, ...],
                             bindings: tuple[tuple[str, str, str, str], ...],
                             presented_at: str, approved_at: str, expires_at: str,
                             max_sends: int, signing_key: bytes,
                             user_decision: Callable[[], bool],
                             source: str = "LINUX_INTERACTIVE_USER_DECISION",
                             now: datetime | None = None) -> LinuxSendConsent:
    """Only a trusted interactive host may supply the decision callback/key."""
    if len(signing_key) < 32 or user_decision() is not True:
        raise P7Stop("LINUX_USER_DECISION_UNVERIFIED")
    authority = SendAuthority(targets, presented_at, approved_at, expires_at, source,
                              "IRREVERSIBLE_HH_SUBMIT", max_sends, consent_bindings=bindings)
    _validate(authority, bindings, now or datetime.now(timezone.utc))
    nonce = secrets.token_hex(32)
    raw = _canonical(_payload(authority, bindings, nonce))
    return LinuxSendConsent(authority, bindings, nonce, "sha256:" + hashlib.sha256(raw).hexdigest(),
                            hmac.new(signing_key, raw, hashlib.sha256).hexdigest())


def verify_linux_send_consent(consent: LinuxSendConsent, *, signing_key: bytes,
                              now: datetime | None = None) -> None:
    _validate(consent.authority, consent.bindings, now or datetime.now(timezone.utc))
    raw = _canonical(_payload(consent.authority, consent.bindings, consent.nonce))
    if (len(signing_key) < 32 or len(consent.nonce) != 64
        or consent.binding_sha256 != "sha256:" + hashlib.sha256(raw).hexdigest()
        or not hmac.compare_digest(consent.signature, hmac.new(signing_key, raw, hashlib.sha256).hexdigest())):
        raise P7Stop("LINUX_CONSENT_SIGNATURE_INVALID")


def _private(path: Path, directory: bool = False) -> None:
    info = path.lstat()
    if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
        or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise P7Stop("LINUX_CONSENT_STORE_NOT_PRIVATE")


def initialize_replay_store(path: Path) -> None:
    """Explicit host provisioning; missing stores are never silently reset."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(path.parent, True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write('[]')
        stream.flush()
        os.fsync(stream.fileno())


def consume_linux_send_consent(consent: LinuxSendConsent, *, signing_key: bytes,
                               replay_store_path: Path, now: datetime | None = None) -> None:
    verify_linux_send_consent(consent, signing_key=signing_key, now=now)
    path = replay_store_path
    _private(path.parent, True)
    fd = os.open(path.with_suffix(path.suffix + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _private(path.with_suffix(path.suffix + ".lock"))
        try:
            _private(path)
            with open(path) as stream:
                nonces = json.load(stream)
            if not isinstance(nonces, list) or any(not isinstance(n, str) or len(n) != 64 for n in nonces):
                raise ValueError("corrupt")
            if consent.nonce in nonces:
                raise P7Stop("LINUX_CONSENT_REPLAY")
            nonces.append(consent.nonce)
            temp_fd, temp_name = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(temp_fd, "w") as stream:
                    json.dump(nonces, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, path)
                parent_fd = os.open(path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(parent_fd)
                finally:
                    os.close(parent_fd)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
        except (OSError, ValueError) as exc:
            raise P7Stop("LINUX_CONSENT_REPLAY_STORE_INVALID") from exc


@contextmanager
def linux_send_authority(consent: LinuxSendConsent, *, signing_key: bytes,
                         replay_store_path: Path, invalidation_store_path: Path,
                         now: datetime | None = None) -> Iterator[tuple[SendAuthority, Callable]]:
    """Consume once per invocation; repeated checks remain valid only in context."""
    from hh_retrieval.action3_jd_invalidation import assert_not_invalidated
    for target, binding in zip(consent.authority.targets, consent.bindings, strict=True):
        assert_not_invalidated(invalidation_store_path, opportunity_id=target.opportunity_id,
                           vacancy_id=target.vacancy_id, accepted_exact_jd_sha256=binding[1])
    consume_linux_send_consent(consent, signing_key=signing_key,
                               replay_store_path=replay_store_path, now=now)
    live = True
    def decision(candidate: SendAuthority) -> bool:
        if not live or candidate is not consent.authority:
            return False
        for target, binding in zip(candidate.targets, consent.bindings, strict=True):
            assert_not_invalidated(invalidation_store_path, opportunity_id=target.opportunity_id,
                                   vacancy_id=target.vacancy_id, accepted_exact_jd_sha256=binding[1])
        return True
    try:
        yield consent.authority, decision
    finally:
        live = False
