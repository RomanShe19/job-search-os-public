from hh_retrieval.redaction import REDACTED, redact_headers, redact_text, safe_exception_message


def test_sensitive_headers_are_redacted() -> None:
    result = redact_headers(
        {
            "Cookie": "hhtoken=secret",
            "Authorization": "Bearer secret-token",
            "User-Agent": "example",
        }
    )

    assert result["Cookie"] == REDACTED
    assert result["Authorization"] == REDACTED
    assert result["User-Agent"] == "example"


def test_text_redaction_removes_hh_session_values() -> None:
    text = (
        "Cookie: hhtoken=supersecret; _xsrf=xsrfsecret\n"
        "Authorization: Bearer token-secret\n"
        "curl --cookie 'hhtoken=anothersecret; _xsrf=anotherxsrf' https://hh.ru/"
    )

    redacted = redact_text(text)

    assert "supersecret" not in redacted
    assert "xsrfsecret" not in redacted
    assert "token-secret" not in redacted
    assert "anothersecret" not in redacted
    assert "anotherxsrf" not in redacted
    assert REDACTED in redacted


def test_curl_cookie_argument_redacts_unknown_cookie_names() -> None:
    text = "curl -b 'unknown_session_cookie=ultrasecret; preference=x' https://hh.ru/"

    redacted = redact_text(text)

    assert "ultrasecret" not in redacted
    assert "unknown_session_cookie" not in redacted
    assert "preference=x" not in redacted
    assert f"-b {REDACTED}" in redacted


def test_curl_sensitive_header_argument_is_redacted() -> None:
    text = "curl -H 'Cookie: unknown_cookie=secret' -H 'Authorization: Bearer token' https://hh.ru/"

    redacted = redact_text(text)

    assert "unknown_cookie" not in redacted
    assert "secret" not in redacted
    assert "Bearer token" not in redacted
    assert redacted.count(REDACTED) >= 2


def test_exception_message_is_redacted_before_logging() -> None:
    message = safe_exception_message(RuntimeError("Cookie: hhtoken=exceptionsecret; _xsrf=x"))

    assert "exceptionsecret" not in message
    assert REDACTED in message
