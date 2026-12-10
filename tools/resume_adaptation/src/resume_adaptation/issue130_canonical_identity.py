from __future__ import annotations

import hashlib
from pathlib import Path

from hh_retrieval.browser_extension_get_only import launch_dedicated_chrome_get_only

from .runtime_paths import default_state_root
from .editor_get_only_transport import BrowserNativeEditorGetOnlyFetcher
from .hh_resume_fork_surface_probe import Buttons

CANONICAL_FINGERPRINT = (
    "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b"
)
PROFILE_URL = "https://hh.ru/applicant/profile/me"


class Issue130CanonicalIdentityError(RuntimeError):
    pass


def issue130_state_dir() -> Path:
    root = default_state_root() / "issue130"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _profile_card_ids() -> set[str]:
    with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=45) as fetcher:
        extension_id = launch_dedicated_chrome_get_only()
        fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15)
        fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15)
        capture = fetcher.capture(PROFILE_URL)
    if capture.status_code != 200:
        raise Issue130CanonicalIdentityError("ISSUE130_PROFILE_READBACK_HTTP_INVALID")
    parser = Buttons()
    parser.feed(capture.html)
    return set(parser.card_ids)


def profile_resume_fingerprints() -> set[str]:
    return {
        "sha256:" + hashlib.sha256(resume_id.encode()).hexdigest()
        for resume_id in _profile_card_ids()
    }


def resolve_resume_id_by_fingerprint(fingerprint: str) -> str:
    if not isinstance(fingerprint, str) or not fingerprint.startswith("sha256:"):
        raise Issue130CanonicalIdentityError("ISSUE130_FINGERPRINT_INVALID")
    matches = [
        resume_id
        for resume_id in _profile_card_ids()
        if "sha256:" + hashlib.sha256(resume_id.encode()).hexdigest() == fingerprint
    ]
    if len(matches) != 1:
        raise Issue130CanonicalIdentityError("ISSUE130_RESUME_IDENTITY_NOT_UNIQUE")
    return matches[0]


def resolve_canonical_resume_id() -> str:
    try:
        return resolve_resume_id_by_fingerprint(CANONICAL_FINGERPRINT)
    except Issue130CanonicalIdentityError as exc:
        raise Issue130CanonicalIdentityError(
            "ISSUE130_CANONICAL_IDENTITY_NOT_UNIQUE"
        ) from exc
