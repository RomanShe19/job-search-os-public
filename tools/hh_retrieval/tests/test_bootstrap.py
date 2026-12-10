from __future__ import annotations

import io
import os
import pickle
from dataclasses import asdict
from pathlib import Path

import pytest

from hh_retrieval.bootstrap import (
    SessionInputError,
    SessionInputKind,
    classify_validation_response,
    parse_session_input,
    read_restricted_secret_file,
    read_secret_input,
)
from hh_retrieval.contracts import FailureKind, SessionState


def test_parse_copy_as_curl_extracts_hh_session_without_exposing_secrets() -> None:
    material = parse_session_input(
        "curl 'https://hh.ru/search/vacancy?text=project' "
        "-H 'User-Agent: Example Browser' "
        "-H 'Priority: u=0, i' "
        "-H 'Sec-Fetch-Dest: document' "
        "-H 'Sec-Fetch-Mode: navigate' "
        "-H 'Sec-Fetch-Site: same-origin' "
        "-H 'Sec-Fetch-User: ?1' "
        "-H 'Upgrade-Insecure-Requests: 1' "
        "-H 'Authorization: Bearer should-not-be-preserved' "
        "-H 'Cookie: hhtoken=secret-token; unknown_cookie=another-secret; _xsrf=x'"
    )

    assert material.host == "hh.ru"
    assert material.source_kind is SessionInputKind.CURL
    assert material.cookies == {
        "hhtoken": "secret-token",
        "unknown_cookie": "another-secret",
        "_xsrf": "x",
    }
    assert material.headers == {
        "user-agent": "Example Browser",
        "priority": "u=0, i",
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "same-origin",
        "sec-fetch-user": "?1",
        "upgrade-insecure-requests": "1",
    }
    assert "secret-token" not in repr(material)
    assert "another-secret" not in repr(material)
    assert material.safe_summary() == {
        "host": "hh.ru",
        "source_kind": "curl",
        "cookie_count": 3,
        "header_names": (
            "priority",
            "sec-fetch-dest",
            "sec-fetch-mode",
            "sec-fetch-site",
            "sec-fetch-user",
            "upgrade-insecure-requests",
            "user-agent",
        ),
    }


def test_parse_copy_as_curl_supports_bash_ansi_c_cookie_header() -> None:
    material = parse_session_input(
        r"curl 'https://hh.ru/search/vacancy' -H $'Cookie: hhtoken=abc\041; _xsrf=def'"
    )

    assert material.cookies == {"hhtoken": "abc!", "_xsrf": "def"}


def test_parse_copy_as_curl_supports_bash_ansi_c_cookie_argument() -> None:
    material = parse_session_input(
        r"curl 'https://hh.ru/search/vacancy' -b $'hhtoken=abc\x21; _xsrf=def'"
    )

    assert material.cookies == {"hhtoken": "abc!", "_xsrf": "def"}


def test_parse_copy_as_curl_preserves_unknown_ansi_escape() -> None:
    material = parse_session_input(
        r"curl 'https://hh.ru/search/vacancy' -b $'hhtoken=abc\q; _xsrf=def'"
    )

    assert material.cookies["hhtoken"] == r"abc\q"


def test_session_material_blocks_generic_serialization_paths() -> None:
    material = parse_session_input("Cookie: hhtoken=abc; _xsrf=def")

    with pytest.raises(TypeError):
        asdict(material)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="must not be serialized"):
        pickle.dumps(material)


def test_parse_curl_cookie_argument_and_subdomain() -> None:
    material = parse_session_input(
        "curl --cookie 'session=abc; preference=1' https://spb.hh.ru/search/vacancy"
    )
    assert material.host == "spb.hh.ru"
    assert material.cookies["session"] == "abc"


@pytest.mark.parametrize(
    "curl_text",
    [
        "curl -H 'Cookie: a=b' https://evil.example/search/vacancy",
        "curl -H 'Cookie: a=b' https://api.hh.ru/vacancies",
        "curl -H 'Cookie: a=b' https://hh.ru/search https://evil.example/",
    ],
)
def test_parse_curl_rejects_non_web_hh_hosts(curl_text: str) -> None:
    with pytest.raises(SessionInputError, match="HH host|one HH host"):
        parse_session_input(curl_text)


def test_parse_cookie_header_uses_explicit_default_hh_host() -> None:
    material = parse_session_input("Cookie: hhtoken=abc; _xsrf=def")
    assert material.host == "hh.ru"
    assert material.source_kind is SessionInputKind.COOKIE_HEADER
    assert material.cookies == {"hhtoken": "abc", "_xsrf": "def"}


def test_parse_netscape_cookie_jar_accepts_hh_domains_and_httponly_rows() -> None:
    material = parse_session_input(
        "# Netscape HTTP Cookie File\n"
        "#HttpOnly_.hh.ru\tTRUE\t/\tTRUE\t0\thhtoken\tabc\n"
        ".hh.ru\tTRUE\t/\tTRUE\t0\t_xsrf\tdef\n"
    )
    assert material.source_kind is SessionInputKind.NETSCAPE_COOKIE_JAR
    assert material.host == "hh.ru"
    assert material.cookies == {"hhtoken": "abc", "_xsrf": "def"}


def test_parse_netscape_cookie_jar_rejects_non_hh_domain() -> None:
    with pytest.raises(SessionInputError, match="HH host"):
        parse_session_input(
            "# Netscape HTTP Cookie File\n"
            ".evil.example\tTRUE\t/\tTRUE\t0\tsession\tabc\n"
        )


def test_read_secret_input_has_size_limit_and_rejects_empty() -> None:
    assert read_secret_input(io.StringIO("Cookie: a=b"), max_chars=50) == "Cookie: a=b"
    with pytest.raises(SessionInputError, match="empty"):
        read_secret_input(io.StringIO("   "))
    with pytest.raises(SessionInputError, match="size limit"):
        read_secret_input(io.StringIO("x" * 11), max_chars=10)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission contract")
def test_restricted_secret_file_rejects_group_or_other_permissions(tmp_path: Path) -> None:
    path = tmp_path / "cookies.txt"
    path.write_text("Cookie: a=b", encoding="utf-8")
    path.chmod(0o644)

    with pytest.raises(SessionInputError, match="group/others"):
        read_restricted_secret_file(path)

    path.chmod(0o600)
    assert read_restricted_secret_file(path) == "Cookie: a=b"


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink contract")
def test_restricted_secret_file_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "real-cookies.txt"
    target.write_text("Cookie: a=b", encoding="utf-8")
    target.chmod(0o600)
    link = tmp_path / "cookies-link.txt"
    link.symlink_to(target)

    with pytest.raises(SessionInputError, match="symbolic link"):
        read_restricted_secret_file(link)


def test_validation_classifier_ready_requires_expected_hh_path() -> None:
    result = classify_validation_response(
        status_code=200,
        final_url="https://hh.ru/applicant/resumes",
        body="<html>account page</html>",
        expected_path_prefix="/applicant/resumes",
    )
    assert result.state is SessionState.READY
    assert result.failure is None


def test_validation_classifier_does_not_treat_arbitrary_hh_200_as_ready() -> None:
    without_expected_path = classify_validation_response(
        status_code=200,
        final_url="https://hh.ru/",
        body="<html>home</html>",
    )
    assert without_expected_path.state is SessionState.UNKNOWN

    wrong_path = classify_validation_response(
        status_code=200,
        final_url="https://hh.ru/search/vacancy",
        body="<html>search</html>",
        expected_path_prefix="/applicant/resumes",
    )
    assert wrong_path.state is SessionState.UNKNOWN


def test_validation_classifier_detects_login_redirect() -> None:
    result = classify_validation_response(
        status_code=200,
        final_url="https://hh.ru/account/login?backurl=%2Fapplicant%2Fresumes",
        body="login",
        expected_path_prefix="/applicant/resumes",
    )
    assert result.state is SessionState.EXPIRED
    assert result.failure is FailureKind.SESSION_EXPIRED


def test_validation_classifier_detects_challenge_and_rate_limit() -> None:
    challenged = classify_validation_response(
        status_code=403,
        final_url="https://hh.ru/applicant/resumes",
        body="CAPTCHA",
        expected_path_prefix="/applicant/resumes",
    )
    assert challenged.state is SessionState.CHALLENGED
    assert challenged.failure is FailureKind.SESSION_CHALLENGED

    limited = classify_validation_response(
        status_code=429,
        final_url="https://hh.ru/applicant/resumes",
        body="too many requests",
        expected_path_prefix="/applicant/resumes",
    )
    assert limited.state is SessionState.UNKNOWN
    assert limited.failure is FailureKind.RATE_LIMITED


def test_validation_classifier_rejects_redirect_outside_hh() -> None:
    result = classify_validation_response(
        status_code=200,
        final_url="https://evil.example/",
        body="ok",
        expected_path_prefix="/applicant/resumes",
    )
    assert result.state is SessionState.UNKNOWN
    assert result.failure is FailureKind.SESSION_INVALID
