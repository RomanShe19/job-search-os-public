from __future__ import annotations

import hashlib

import pytest

from resume_adaptation.hh_application_surface import (
    ApplicationCoordinator, HHApplicationSurfaceError,
)


def _fingerprint(raw: str) -> str:
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def test_generic_title_accepts_one_exact_existing_fork() -> None:
    raw = "verified_fork_0068_123456"
    coordinator = ApplicationCoordinator()
    assert coordinator._begin(
        action="write_batch_exact_title",
        url=f"https://hh.ru/resume/edit/{raw}/position",
        vacancy_id=None,
        target_fingerprint=_fingerprint(raw),
        role_queries=("Менеджер проектов (Офис)",),
    ) == 1


@pytest.mark.parametrize("fingerprint", [
    "sha256:" + "a" * 64,
    "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b",
    "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62",
])
def test_generic_title_rejects_unowned_and_protected(fingerprint: str) -> None:
    with pytest.raises(HHApplicationSurfaceError):
        ApplicationCoordinator()._begin(
            action="write_batch_exact_title",
            url="https://hh.ru/resume/edit/different_fork_123456/position",
            vacancy_id=None,
            target_fingerprint=fingerprint,
            role_queries=("Точный заголовок",),
        )


def test_generic_draft_validates_fingerprint() -> None:
    raw = "verified_fork_0065_123456"
    assert ApplicationCoordinator()._begin(
        action="advance_batch_verified_fork",
        url=f"https://hh.ru/profile/resume?resume={raw}",
        vacancy_id=None,
        target_fingerprint=_fingerprint(raw),
        role_queries=("BATCH_INSPECT_FORK", "Проектный менеджер"),
    ) == 1
    with pytest.raises(HHApplicationSurfaceError):
        ApplicationCoordinator()._begin(
            action="advance_batch_verified_fork",
            url=f"https://hh.ru/profile/resume?resume={raw}",
            vacancy_id=None,
            target_fingerprint=_fingerprint(raw),
            role_queries=("BATCH_ADVANCE_FORK", "  Проектный менеджер"),
        )
