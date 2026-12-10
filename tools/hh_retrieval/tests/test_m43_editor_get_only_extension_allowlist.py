from __future__ import annotations

from pathlib import Path


def _service_worker_source() -> str:
    return (
        Path(__file__).resolve().parents[1]
        / "browser_extension"
        / "phase15_native"
        / "service_worker.js"
    ).read_text(encoding="utf-8")


def test_extension_keeps_explicit_get_and_narrow_editor_allowlist() -> None:
    source = _service_worker_source()

    assert 'method: "GET"' in source
    assert 'credentials: "include"' in source
    assert 'target.hostname.toLowerCase() !== "hh.ru"' in source
    assert 'target.pathname === "/applicant/profile/me"' in source
    assert "GET_ONLY_RESUME_PATH.test(target.pathname)" in source
    assert "GET_ONLY_RESUME_EDITOR_PATH.test(target.pathname)" in source
    assert "GET_ONLY_PROFILE_EDITOR_PATH.test(target.pathname)" in source
    assert 'entries[0][0] === "resumeFrom"' in source
    assert "GET_ONLY_RESUME_ID.test(entries[0][1])" in source
    assert "position|keySkills|about|certificate" in source
    assert "experience|primaryEducation|additionalEducation" in source


def test_extension_does_not_add_language_route_or_mutating_fetch_method() -> None:
    source = _service_worker_source()

    assert "/language" not in source
    assert 'method: "PUT"' not in source
    assert 'method: "PATCH"' not in source
    assert 'method: "DELETE"' not in source
