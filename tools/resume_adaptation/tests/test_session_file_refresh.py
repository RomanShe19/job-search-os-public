from __future__ import annotations

from pathlib import Path

import pytest

from resume_adaptation.session_file_refresh import (
    SessionFileRefreshError,
    seal_session_from_file,
)


VALID_CURL = "curl 'https://hh.ru/applicant/resumes' -H 'Cookie: hhtoken=abc; hhuid=def'"


def test_seal_session_from_file_reads_valid_external_file(tmp_path: Path) -> None:
    source = tmp_path / "hh-curl.txt"
    source.write_text(VALID_CURL, encoding="utf-8")
    captured: dict[str, object] = {}

    def fake_sealer(raw: str, *, replace: bool = False) -> Path:
        captured["raw"] = raw
        captured["replace"] = replace
        return tmp_path / "hh_session.dpapi"

    output = seal_session_from_file(
        source,
        repo_root=tmp_path / "different-repo-root",
        sealer=fake_sealer,
    )

    assert output == tmp_path / "hh_session.dpapi"
    assert captured == {"raw": VALID_CURL, "replace": True}


def test_seal_session_from_file_accepts_utf8_bom(tmp_path: Path) -> None:
    source = tmp_path / "hh-curl.txt"
    source.write_text(VALID_CURL, encoding="utf-8-sig")
    captured: dict[str, object] = {}

    def fake_sealer(raw: str, *, replace: bool = False) -> Path:
        captured["raw"] = raw
        captured["replace"] = replace
        return tmp_path / "hh_session.dpapi"

    seal_session_from_file(
        source,
        repo_root=tmp_path / "different-repo-root",
        sealer=fake_sealer,
    )

    assert captured == {"raw": VALID_CURL, "replace": True}


def test_seal_session_from_file_rejects_relative_path() -> None:
    with pytest.raises(SessionFileRefreshError, match="SESSION_FILE_PATH_NOT_ABSOLUTE"):
        seal_session_from_file("hh-curl.txt")


def test_seal_session_from_file_rejects_file_inside_repository(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    source = repo_root / "hh-curl.txt"
    source.write_text(VALID_CURL, encoding="utf-8")

    with pytest.raises(SessionFileRefreshError, match="SESSION_FILE_INSIDE_REPOSITORY"):
        seal_session_from_file(source, repo_root=repo_root)


def test_seal_session_from_file_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SessionFileRefreshError, match="SESSION_FILE_NOT_FOUND"):
        seal_session_from_file(tmp_path / "missing.txt", repo_root=tmp_path / "repo")


def test_seal_session_from_file_rejects_noncanonical_hh_host_before_sealing(tmp_path: Path) -> None:
    source = tmp_path / "hh-curl.txt"
    source.write_text(
        "curl 'https://spb.hh.ru/applicant/resumes' -H 'Cookie: hhtoken=abc'",
        encoding="utf-8",
    )
    called = False

    def fake_sealer(raw: str, *, replace: bool = False) -> Path:
        nonlocal called
        called = True
        return tmp_path / "hh_session.dpapi"

    with pytest.raises(SessionFileRefreshError, match="SESSION_FILE_NONCANONICAL_HH_HOST"):
        seal_session_from_file(source, repo_root=tmp_path / "repo", sealer=fake_sealer)

    assert called is False


def test_seal_session_from_file_rejects_missing_auth_cookie_before_sealing(tmp_path: Path) -> None:
    source = tmp_path / "hh-curl.txt"
    source.write_text(
        "curl 'https://hh.ru/applicant/resumes' -H 'Cookie: hhuid=def; _xsrf=x'",
        encoding="utf-8",
    )
    called = False

    def fake_sealer(raw: str, *, replace: bool = False) -> Path:
        nonlocal called
        called = True
        return tmp_path / "hh_session.dpapi"

    with pytest.raises(SessionFileRefreshError, match="SESSION_FILE_AUTH_COOKIE_MISSING"):
        seal_session_from_file(source, repo_root=tmp_path / "repo", sealer=fake_sealer)

    assert called is False


def test_seal_session_from_file_does_not_call_sealer_for_invalid_input(tmp_path: Path) -> None:
    source = tmp_path / "hh-curl.txt"
    source.write_text("curl", encoding="utf-8")
    called = False

    def fake_sealer(raw: str, *, replace: bool = False) -> Path:
        nonlocal called
        called = True
        return tmp_path / "hh_session.dpapi"

    with pytest.raises(ValueError):
        seal_session_from_file(source, repo_root=tmp_path / "repo", sealer=fake_sealer)

    assert called is False
